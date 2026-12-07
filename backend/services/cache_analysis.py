"""Cache analysis (D77-D81): license, dependencies and summary of requested upstream files, from local data only.

Run by `pythia cache analyse` (a host timer), never by the server: downloads and pages are not slowed. Only files
in the cache (downloaded by a client) are analysed, each exactly once: from the cached `.metadata`, else from the
METADATA / PKG-INFO inside the stored wheel or sdist (D78). A file without readable metadata is marked as analysed
too (license "Unknown"), so no run ever looks at it again. Projects whose page was stored before the `status` /
`latest_version` columns existed are completed here as well.
"""

import asyncio
import dataclasses
import datetime as dt
import logging
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from packaging import metadata
from packaging.requirements import InvalidRequirement, Requirement
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import UpstreamFile, UpstreamProject
from backend.index import names
from backend.index.distributions import InvalidDistributionError, core_metadata
from backend.storage.filesystem import FileSystemStorage
from backend.upstream import licenses, pages

if TYPE_CHECKING:
  import uuid

logger = logging.getLogger(__name__)

BATCH = 200


@dataclasses.dataclass(frozen=True)
class AnalysisResult:
  """What a run did.

  Attributes:
    analysed: Files analysed.
    projects: Projects whose status and latest version were completed from their stored page.
    files: Every file analysed, with what was found.
  """

  analysed: int
  projects: int
  files: list[tuple[str, 'FileFacts']] = dataclasses.field(default_factory=list)


@dataclasses.dataclass(frozen=True)
class FileFacts:
  """What the core metadata of a file says.

  Attributes:
    license: License group (D81).
    license_raw: Declared license values.
    summary: Summary.
    requires: Requires-Dist, one entry per line: `name` (normalized), `optional` (only with an extra) and the
      `requirement` as written (specifiers and markers, for the dependency resolver).
    requires_python: Requires-Python.
  """

  license: str
  license_raw: dict[str, Any] | None
  summary: str | None
  requires: list[dict[str, Any]]
  requires_python: str | None = None


UNREADABLE = FileFacts(license=licenses.UNKNOWN, license_raw=None, summary=None, requires=[])


def requires_of(values: list[str]) -> list[dict[str, Any]]:
  """Requires-Dist lines as stored (unparsable lines are left out).

  Args:
    values: The Requires-Dist values.

  Returns:
    One entry per line: `name`, `optional`, `requirement`.
  """
  found: list[dict[str, Any]] = []
  for value in values:
    try:
      requirement = Requirement(value)
    except InvalidRequirement:
      continue
    optional = requirement.marker is not None and 'extra' in str(requirement.marker)
    found.append({'name': names.normalize(requirement.name), 'optional': optional, 'requirement': str(requirement)})
  return found


def facts(data: bytes) -> FileFacts:
  """Read license, summary and dependencies from a core metadata file (lenient: upstream data is not validated).

  Args:
    data: METADATA / PKG-INFO bytes.

  Returns:
    The facts.
  """
  raw, _unparsed = metadata.parse_email(data)
  expression = raw.get('license_expression')
  declared = raw.get('license')
  classifiers = list(raw.get('classifiers', []))
  summary = raw.get('summary')
  return FileFacts(
    license=licenses.group(expression, declared, classifiers),
    license_raw=licenses.raw(expression, declared, classifiers),
    summary=summary[:1000] if summary is not None and summary.strip() else None,
    requires=requires_of(list(raw.get('requires_dist', []))),
    requires_python=(raw.get('requires_python') or None),
  )


def local_facts(storage: FileSystemStorage, sha256: str, filename: str) -> FileFacts | None:
  """The facts of a file from local data (blocking).

  Args:
    storage: The cache storage.
    sha256: The file's digest.
    filename: Its name.

  Returns:
    The facts; None if neither the `.metadata` nor the file is on disk.
  """
  key = f'{sha256[:2]}/{sha256}/{filename}'
  try:
    if storage.exists(f'{key}.metadata'):
      return facts(storage.path(f'{key}.metadata').read_bytes())
    if storage.exists(key):
      with storage.path(key).open('rb') as source:
        return facts(core_metadata(source, filename))
  except (InvalidDistributionError, OSError, ValueError) as exc:
    logger.info('no readable metadata in %s: %s', filename, exc)
    return UNREADABLE
  return None


async def _complete_projects(session: AsyncSession, *, again: bool) -> int:
  query = sa.select(UpstreamProject.id).where(UpstreamProject.found.is_(True))
  ids = list(await session.scalars(query if again else query.where(UpstreamProject.status.is_(None))))
  completed = 0
  for project_id in ids:
    page = await session.scalar(sa.select(UpstreamProject.page).where(UpstreamProject.id == project_id))
    if not isinstance(page, dict):
      continue
    completed += 1
    versions = list(page.get('versions', []))
    status = page.get('status') or 'active'
    await session.execute(
      sa.update(UpstreamProject).where(UpstreamProject.id == project_id).values(status=status, latest_version=page.get('latest') or pages.latest(versions))
    )
    await session.commit()
  return completed


async def analyse(session: AsyncSession, storage: FileSystemStorage, now: dt.datetime, *, again: bool = False) -> AnalysisResult:
  """Analyse every cached file not analysed yet (each file once).

  Args:
    session: The database session.
    storage: The cache storage.
    now: Current time.
    again: Also files analysed before, and every project's status and latest version (e.g. after a change to the
      license grouping).

  Returns:
    The counts and the files analysed.
  """
  projects = await _complete_projects(session, again=again)
  files: list[tuple[str, FileFacts]] = []
  after: uuid.UUID | None = None
  while True:
    query = sa.select(UpstreamFile.id, UpstreamFile.sha256, UpstreamFile.filename).where(UpstreamFile.cached_at.is_not(None))
    if not again:
      query = query.where(UpstreamFile.analysed_at.is_(None))
    if after is not None:
      query = query.where(UpstreamFile.id > after)
    batch: list[tuple[uuid.UUID, str, str]] = [
      (row.id, row.sha256, row.filename) for row in await session.execute(query.order_by(UpstreamFile.id).limit(BATCH))
    ]
    if not batch:
      break
    after = batch[-1][0]
    for row_id, sha256, filename in batch:
      # nothing on disk although cached (removed by hand): marked as analysed all the same, never looked at again
      found = await asyncio.to_thread(local_facts, storage, sha256, filename) or UNREADABLE
      files.append((filename, found))
      values = dataclasses.asdict(found) | {'analysed_at': now}
      if found.requires_python is None:
        values.pop('requires_python')  # keep the value from the page
      await session.execute(sa.update(UpstreamFile).where(UpstreamFile.id == row_id).values(**values))
    await session.commit()  # short transactions: the server keeps writing meanwhile
  return AnalysisResult(analysed=len(files), projects=projects, files=files)
