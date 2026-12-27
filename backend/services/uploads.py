"""Uploads through the legacy upload API (twine, `uv publish`): validation (D50), storage and catalogue entries."""

import asyncio
import dataclasses
import hashlib
import hmac
from typing import Any, BinaryIO

import sqlalchemy as sa
from packaging.utils import canonicalize_version
from packaging.version import InvalidVersion, Version
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.problems import Problem
from backend.auth.permissions import GlobalPermission, ProjectAction
from backend.auth.principal import Principal, PrincipalKind
from backend.db.base import utcnow
from backend.db.models import DistributionFile, PackageType, Project, ProjectStatus, Release
from backend.index import distributions, names, readme
from backend.services import projects as project_service
from backend.services.stored_files import lock_file
from backend.storage.filesystem import FileSystemStorage
from backend.upstream.client import UpstreamClient

CHUNK = 1024 * 1024
# twine's and uv's --skip-existing look for this text in a 400/409 response
FILE_EXISTS = 'File already exists'


@dataclasses.dataclass(frozen=True)
class UploadForm:
  """The relevant fields of an upload request.

  Attributes:
    name: Project name.
    version: Version.
    filetype: `bdist_wheel` or `sdist`.
    pyversion: Python tag (`source` for sdists).
    filename: Name of the uploaded file.
    sha256_digest: SHA-256 hex digest sent by the client, if any.
    md5_digest: MD5 hex digest sent by the client, if any.
    blake2_256_digest: BLAKE2b-256 hex digest sent by the client, if any.
    user_agent: The client's User-Agent.
  """

  name: str
  version: str
  filetype: str
  pyversion: str
  filename: str
  sha256_digest: str | None
  md5_digest: str | None
  blake2_256_digest: str | None
  user_agent: str | None


@dataclasses.dataclass(frozen=True)
class _Checked:
  inspected: distributions.Inspected
  size: int
  sha256: str
  blake2b_256: str
  metadata_sha256: str | None
  readme_html: str | None


def _digests(source: BinaryIO) -> tuple[int, str, str, str]:
  sha256, blake2, md5 = hashlib.sha256(), hashlib.blake2b(digest_size=32), hashlib.md5(usedforsecurity=False)
  size = 0
  source.seek(0)
  while chunk := source.read(CHUNK):
    size += len(chunk)
    sha256.update(chunk)
    blake2.update(chunk)
    md5.update(chunk)
  return size, sha256.hexdigest(), blake2.hexdigest(), md5.hexdigest()


def _check(source: BinaryIO, form: UploadForm) -> _Checked:
  # blocking: hashes the file, opens the archive, renders the README
  size, sha256, blake2, md5 = _digests(source)
  if size == 0:
    raise Problem(400, 'Invalid distribution', 'the uploaded file is empty')
  sent = {'sha256_digest': (form.sha256_digest, sha256), 'md5_digest': (form.md5_digest, md5), 'blake2_256_digest': (form.blake2_256_digest, blake2)}
  if all(value is None for value, _ in sent.values()):
    raise Problem(400, 'Missing digest', 'send sha256_digest (or blake2_256_digest / md5_digest)')
  for field, (value, actual) in sent.items():
    if value is not None and not hmac.compare_digest(value.strip().lower().encode(), actual.encode()):
      raise Problem(400, 'Digest mismatch', f'{field} does not match the uploaded file')
  try:
    inspected = distributions.inspect(source, form.filename)
  except distributions.InvalidDistributionError as exc:
    raise Problem(400, 'Invalid distribution', str(exc)) from exc
  _check_form(form, inspected)
  description = inspected.core_metadata.get('description')
  content_type = inspected.core_metadata.get('description_content_type')
  return _Checked(
    inspected=inspected,
    size=size,
    sha256=sha256,
    blake2b_256=blake2,
    metadata_sha256=hashlib.sha256(inspected.metadata_bytes).hexdigest() if inspected.serve_metadata else None,
    readme_html=readme.render(description if isinstance(description, str) else None, content_type if isinstance(content_type, str) else None),
  )


def _check_form(form: UploadForm, inspected: distributions.Inspected) -> None:
  if names.normalize(form.name) != names.normalize(inspected.name):
    raise Problem(400, 'Invalid distribution', f'form name {form.name!r} does not match the metadata name {inspected.name!r}')
  try:
    form_version = Version(form.version)
  except InvalidVersion:
    raise Problem(400, 'Invalid distribution', f'invalid version {form.version!r}') from None
  if form_version != inspected.version:
    raise Problem(400, 'Invalid distribution', f'form version {form.version!r} does not match the metadata version {inspected.version}')
  if form.filetype != inspected.packagetype.value:
    raise Problem(400, 'Invalid distribution', f'filetype {form.filetype!r} does not match the file')


def _new_release(project: Project, checked: _Checked) -> Release:
  meta: dict[str, Any] = checked.inspected.core_metadata
  version = checked.inspected.version
  keywords = meta.get('keywords')
  return Release(
    project_id=project.id,
    version=str(version),
    canonical_version=canonicalize_version(version),
    summary=(str(meta['summary'])[:512] if meta.get('summary') else None),
    requires_python=meta.get('requires_python'),
    keywords=(', '.join(keywords) if isinstance(keywords, list) else None),
    metadata_version=str(meta.get('metadata_version')),
    core_metadata={key: value for key, value in meta.items() if key != 'description'},
    description_content_type=meta.get('description_content_type'),
    readme_html=checked.readme_html,
  )


async def _ensure_may_upload(session: AsyncSession, principal: Principal, name: str) -> None:
  project = await project_service.find_project(session, name)
  if project is not None:
    await project_service.ensure_can(session, principal, project, ProjectAction.UPLOAD)
  elif not principal.has(GlobalPermission.PROJECT_CREATE) or not principal.covers(names.normalize(name)):
    raise Problem(403, 'Permission denied', f'not allowed to create project {name!r}')


async def _target_project(session: AsyncSession, principal: Principal, name: str, upstream: UpstreamClient) -> Project:
  project = await project_service.find_project(session, name)
  if project is None:
    return await project_service.create_project(session, principal, name, upstream)
  await project_service.ensure_can(session, principal, project, ProjectAction.UPLOAD)
  if project.status in {ProjectStatus.ARCHIVED, ProjectStatus.QUARANTINED}:
    raise Problem(400, 'Uploads refused', f'project {project.name!r} is {project.status.value}')
  return project


async def upload(
  session: AsyncSession, storage: FileSystemStorage, upstream: UpstreamClient, principal: Principal, *, form: UploadForm, source: BinaryIO
) -> DistributionFile:
  """Validate an upload, store the file (and its core metadata file) and add it to the catalogue.

  A new project is created with the uploader as owner (needs `project.create`); an existing one needs the upload
  right (owner or maintainer, or `project.manage_any`). An existing filename is refused (D13).

  Args:
    session: The database session.
    storage: Local file storage.
    upstream: The upstream client (name check of new projects).
    principal: The uploader.
    form: The form fields.
    source: The uploaded file (seekable).

  Returns:
    The new file.

  Raises:
    Problem: 400 for invalid uploads and existing files, 403 without permission.
  """
  # rights first (by the form's name; the file must carry the same name): nobody without them gets the file read or
  # learns which filenames exist
  await _ensure_may_upload(session, principal, form.name)
  if await session.scalar(sa.select(DistributionFile.id).where(DistributionFile.filename == form.filename)) is not None:
    raise Problem(400, FILE_EXISTS, f'{form.filename} exists; filenames cannot be overwritten')
  checked = await asyncio.to_thread(_check, source, form)
  inspected = checked.inspected

  project = await _target_project(session, principal, inspected.name, upstream)
  canonical = canonicalize_version(inspected.version)
  release = await session.scalar(sa.select(Release).where(Release.project_id == project.id, Release.canonical_version == canonical))
  if release is None:
    release = _new_release(project, checked)
    session.add(release)
    await session.flush()
  elif inspected.packagetype == PackageType.SDIST:
    existing = await session.scalar(
      sa.select(DistributionFile.filename).where(DistributionFile.release_id == release.id, DistributionFile.packagetype == PackageType.SDIST),
    )
    if existing is not None:
      raise Problem(400, 'Invalid distribution', f'release {release.version} already has an sdist ({existing})')

  row = DistributionFile(
    release_id=release.id,
    filename=form.filename,
    packagetype=inspected.packagetype,
    python_version=form.pyversion or ('source' if inspected.packagetype == PackageType.SDIST else 'unknown'),
    requires_python=inspected.core_metadata.get('requires_python'),
    size=checked.size,
    sha256=checked.sha256,
    blake2b_256=checked.blake2b_256,
    metadata_sha256=checked.metadata_sha256,
    uploaded_by_user_id=principal.id if principal.kind == PrincipalKind.USER else None,
    uploaded_by_service_account_id=principal.id if principal.kind == PrincipalKind.SERVICE_ACCOUNT else None,
    uploaded_by_label=principal.label,
    uploaded_via=(form.user_agent or '')[:300] or None,
  )
  session.add(row)
  project.updated_at = utcnow()
  try:
    await session.flush()
  except IntegrityError:  # a concurrent upload of the same filename won
    raise Problem(400, FILE_EXISTS, f'{form.filename} exists; filenames cannot be overwritten') from None

  def store() -> None:
    source.seek(0)
    storage.write(row.storage_key, source)
    if checked.metadata_sha256 is not None:
      storage.write_bytes(f'{row.storage_key}.metadata', inspected.metadata_bytes)

  await lock_file(session, checked.sha256)  # a deletion of the same file may still be removing it from the storage
  await asyncio.to_thread(store)
  return row
