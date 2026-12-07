"""Import distributions from a folder (migration from another index): upload each file as the system, keep its disk date."""

import asyncio
import dataclasses
import datetime as dt
import enum
import hashlib
import os
import pathlib
import shutil
import subprocess  # `stat` for the birth time on Linux (fixed arguments, no shell)
import uuid
from collections.abc import Iterator

import sqlalchemy as sa
from packaging import utils
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.problems import Problem
from backend.auth.permissions import GlobalPermission, expand
from backend.auth.principal import Principal, PrincipalKind
from backend.db.models import DistributionFile, PackageType, Project, Release
from backend.services import uploads
from backend.storage.filesystem import FileSystemStorage
from backend.upstream.client import UpstreamClient

CHUNK = 1024 * 1024
USER_AGENT = 'pythia import'


class Outcome(enum.StrEnum):
  """What happened to one file.

  Attributes:
    IMPORTED: Uploaded now.
    PRESENT: Pythia already holds this file (same name and content); only its date was corrected.
    REJECTED: Refused (validation, upload policy, a different file with the same name, or a name taken upstream).
  """

  IMPORTED = 'imported'
  PRESENT = 'present'
  REJECTED = 'rejected'


@dataclasses.dataclass(frozen=True)
class FileResult:
  """The result for one file.

  Attributes:
    path: The file.
    outcome: Imported, present or rejected.
    detail: Why it was rejected.
    uploaded_at: The upload date it carries now (imported and present files).
  """

  path: pathlib.Path
  outcome: Outcome
  detail: str | None = None
  uploaded_at: dt.datetime | None = None


def import_principal(*, claim: bool) -> Principal:
  """The system principal imports run as: every permission, but `project.claim` only when asked for.

  Without it, a file of a project whose name exists upstream is rejected (D23), as an upload would be.

  Args:
    claim: Whether names that exist upstream may be taken over.

  Returns:
    The principal.
  """
  permissions = expand({GlobalPermission.ADMIN}) - {GlobalPermission.ADMIN}
  if not claim:
    permissions -= {GlobalPermission.PROJECT_CLAIM}
  return Principal(kind=PrincipalKind.SYSTEM, id=uuid.UUID(int=0), label='system:import', permissions=permissions)


def candidates(folder: pathlib.Path) -> Iterator[pathlib.Path]:
  """Files below a folder, sorted, without hidden files and folders.

  Args:
    folder: The folder.

  Yields:
    The files.
  """
  for path in sorted(folder.rglob('*')):
    relative = path.relative_to(folder)
    if path.is_file() and not any(part.startswith('.') for part in relative.parts):
      yield path


def _birth_time(path: pathlib.Path) -> float | None:
  info = os.stat(path)  # noqa: PTH116  # st_birthtime where the platform has it (macOS, Windows, BSD)
  birth = getattr(info, 'st_birthtime', None)
  if birth is not None:
    return float(birth)
  stat = shutil.which('stat')
  if stat is None:
    return None
  # Linux: Python does not expose it; GNU `stat -c %W` prints 0 (or `-`) when the filesystem does not keep it
  result = subprocess.run([stat, '-c', '%W', '--', str(path)], capture_output=True, text=True, check=False)  # noqa: S603
  value = result.stdout.strip()
  return float(value) if value.isdigit() and int(value) > 0 else None


def disk_date(path: pathlib.Path) -> dt.datetime:
  """When a file was created on disk: the earlier of its birth time (where known) and its modification time.

  Copies made with `cp -p` / `rsync -t` keep the modification time but get a new birth time; the earlier one wins.

  Args:
    path: The file.

  Returns:
    The date (UTC).
  """
  stamps = [path.stat().st_mtime]
  birth = _birth_time(path)
  if birth is not None:
    stamps.append(birth)
  return dt.datetime.fromtimestamp(min(stamps), dt.UTC)


def _sha256(path: pathlib.Path) -> str:
  digest = hashlib.sha256()
  with path.open('rb') as source:
    while chunk := source.read(CHUNK):
      digest.update(chunk)
  return digest.hexdigest()


def _form(path: pathlib.Path, sha256: str) -> uploads.UploadForm:
  # what twine / uv would send; the upload checks it against the file's metadata
  filename = path.name
  if filename.endswith('.whl'):
    try:
      name, version, _build, tags = utils.parse_wheel_filename(filename)
    except (utils.InvalidWheelFilename, ValueError) as exc:
      raise Problem(400, 'Invalid distribution', f'Invalid wheel filename: {exc}') from exc
    filetype, pyversion = PackageType.WHEEL.value, '.'.join(sorted({tag.interpreter for tag in tags}))
  elif filename.endswith('.tar.gz'):
    try:
      name, version = utils.parse_sdist_filename(filename)
    except (utils.InvalidSdistFilename, ValueError) as exc:
      raise Problem(400, 'Invalid distribution', f'Invalid sdist filename: {exc}') from exc
    filetype, pyversion = PackageType.SDIST.value, 'source'
  else:
    raise Problem(400, 'Invalid distribution', 'Invalid file extension: only wheels (.whl) and source distributions (.tar.gz) are accepted')
  return uploads.UploadForm(
    name=str(name),
    version=str(version),
    filetype=filetype,
    pyversion=pyversion,
    filename=filename,
    sha256_digest=sha256,
    md5_digest=None,
    blake2_256_digest=None,
    user_agent=USER_AGENT,
  )


async def _backdate(session: AsyncSession, row: DistributionFile, date: dt.datetime) -> dt.datetime:
  # never later than it is: running the import again changes nothing
  row.uploaded_at = min(row.uploaded_at, date)
  release = await session.get(Release, row.release_id)
  if release is not None:
    release.created_at = min(release.created_at, row.uploaded_at)
    project = await session.get(Project, release.project_id)
    if project is not None:
      project.created_at = min(project.created_at, row.uploaded_at)
  await session.flush()
  return row.uploaded_at


async def import_file(session: AsyncSession, storage: FileSystemStorage, upstream: UpstreamClient, principal: Principal, path: pathlib.Path) -> FileResult:
  """Upload one file (unless pythia holds it already) and date it, its release and project by the file's disk date.

  The caller commits on success and rolls back otherwise (a rejected file may have created a project or release).

  Args:
    session: The database session.
    storage: Local file storage.
    upstream: The upstream client (name check of new projects).
    principal: The importer (see `import_principal`).
    path: The file.

  Returns:
    Imported or present (rejections raise).

  Raises:
    Problem: The file is rejected; the title and detail say why.
  """
  sha256 = await asyncio.to_thread(_sha256, path)
  date = await asyncio.to_thread(disk_date, path)
  existing = await session.scalar(sa.select(DistributionFile).where(DistributionFile.filename == path.name))
  if existing is not None:
    if existing.sha256 != sha256:
      raise Problem(400, uploads.FILE_EXISTS, f'{path.name} exists with different content')
    return FileResult(path, Outcome.PRESENT, uploaded_at=await _backdate(session, existing, date))
  form = _form(path, sha256)
  with path.open('rb') as source:  # read in worker threads by the upload
    row = await uploads.upload(session, storage, upstream, principal, form=form, source=source)
  return FileResult(path, Outcome.IMPORTED, uploaded_at=await _backdate(session, row, date))
