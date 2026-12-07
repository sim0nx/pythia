"""Upstream cache administration (`cache.manage`): overview, eviction rules (D5), preview, run-now, pins, purge."""

import dataclasses
import datetime as dt
from typing import Annotated

import fastapi
import pydantic
import sqlalchemy as sa
from sqlalchemy import orm

from backend.api import state as app_state
from backend.api.problems import Problem
from backend.api.v1.deletion import delete_after_commit
from backend.api.v1.schemas import Strict
from backend.auth.permissions import GlobalPermission
from backend.auth.principal import Principal, require
from backend.db.base import utcnow
from backend.db.engine import DbSession
from backend.db.models import UpstreamFile, UpstreamProject
from backend.index import names
from backend.services import cache_report, eviction
from backend.services.cache_report import ProjectReport
from backend.services.eviction import EvictionCandidate, EvictionRules

router = fastapi.APIRouter(tags=['cache'])

CacheManager = Annotated[Principal, fastapi.Depends(require(GlobalPermission.CACHE_MANAGE))]


class CacheProject(pydantic.BaseModel):
  """An upstream project known to the cache.

  Attributes:
    name: Normalized name.
    pinned: Exempt from eviction.
    found: Upstream has the project.
    files: Cached distribution files.
    bytes: Their size.
    last_download_at: Latest download of a cached file.
    last_requested_at: Latest request for its page.
    status: Upstream status marker (active, archived, quarantined, deprecated).
    latest_version: Newest upstream release.
    versions: Cached versions, oldest first.
    outdated: The newest cached version is older than `latest_version`.
    licenses: License groups of the analysed cached files (D81).
    pending: Cached files not analysed yet (`pythia cache analyse`).
    advisories: OSV advisories affecting a cached version.
    malicious: One of them is a `MAL-*` advisory.
    yanked: Cached versions yanked upstream.
    requests: Downloads from the cache in the statistics period.
  """

  name: str
  pinned: bool
  found: bool
  files: int
  bytes: int
  last_download_at: dt.datetime | None
  last_requested_at: dt.datetime | None
  status: str | None
  latest_version: str | None
  versions: list[str]
  outdated: bool
  licenses: list[str]
  pending: int
  advisories: int
  malicious: bool
  yanked: int
  requests: int


class CacheOverview(pydantic.BaseModel):
  """The cache: totals, eviction rules and projects (those with cached files or pinned first).

  Attributes:
    files: Cached distribution files.
    bytes: Their size.
    rules: The eviction rules.
    projects: Projects, by size.
  """

  files: int
  bytes: int
  rules: EvictionRules
  projects: list[CacheProject]


class EvictionResult(pydantic.BaseModel):
  """Files that a preview would evict, or that a run evicted.

  Attributes:
    files: The files, least recently used first.
    bytes: Bytes freed.
  """

  files: list[EvictionCandidate]
  bytes: int


class PinRequest(Strict):
  """Pin or unpin a project.

  Attributes:
    pinned: Exempt from eviction.
  """

  pinned: bool


class PurgeResult(pydantic.BaseModel):
  """Outcome of a purge.

  Attributes:
    files: Cached distribution files removed.
  """

  files: int


@router.get('/cache')
async def overview(session: DbSession, _manager: CacheManager) -> CacheOverview:
  """The cache with per-project usage.

  Args:
    session: The database session.
    _manager: Requires `cache.manage`.

  Returns:
    The overview.
  """
  cached = UpstreamFile.cached_at.is_not(None)
  query = (
    sa.select(
      UpstreamProject,
      sa.func.count(UpstreamFile.id).filter(cached),
      sa.func.coalesce(sa.func.sum(UpstreamFile.cached_size).filter(cached), 0),
      sa.func.max(UpstreamFile.last_download_at).filter(cached),
    )
    .outerjoin(UpstreamFile, UpstreamFile.project_id == UpstreamProject.id)
    .group_by(UpstreamProject.id)
    .options(orm.defer(UpstreamProject.page))  # megabytes per project, not needed here
  )
  rows = list(await session.execute(query))
  summaries = await cache_report.summaries(session, [row for row, *_ in rows])
  projects = [
    CacheProject(
      name=row.normalized_name,
      pinned=row.pinned,
      found=row.found,
      files=int(files),
      bytes=int(size or 0),
      last_download_at=last_download,
      last_requested_at=row.last_requested_at,
      status=row.status,
      latest_version=row.latest_version,
      **dataclasses.asdict(summaries[row.id]),
    )
    for row, files, size, last_download in rows
  ]
  projects.sort(key=lambda item: (not item.pinned and item.files == 0, -item.bytes, item.name))
  return CacheOverview(
    files=sum(item.files for item in projects), bytes=sum(item.bytes for item in projects), rules=await eviction.load_rules(session), projects=projects
  )


@router.get('/settings/cache-eviction')
async def get_rules(session: DbSession, _manager: CacheManager) -> EvictionRules:
  """The eviction rules.

  Args:
    session: The database session.
    _manager: Requires `cache.manage`.

  Returns:
    The rules.
  """
  return await eviction.load_rules(session)


@router.put('/settings/cache-eviction')
async def put_rules(body: EvictionRules, request: fastapi.Request, session: DbSession, _manager: CacheManager) -> EvictionRules:
  """Change the eviction rules (applied by `pythia cache evict` or run-now).

  Args:
    body: The rules.
    request: The current request.
    session: The database session.
    _manager: Requires `cache.manage`.

  Returns:
    The stored rules.
  """
  await eviction.store_rules(session, body)
  await session.commit()
  await app_state.settings_cache(request).changed()
  return body


@router.post('/cache/eviction/preview')
async def preview(session: DbSession, _manager: CacheManager, body: EvictionRules | None = None) -> EvictionResult:
  """What eviction would remove now.

  Args:
    session: The database session.
    _manager: Requires `cache.manage`.
    body: Rules to try instead of the stored ones.

  Returns:
    The files.
  """
  files = await eviction.preview(session, utcnow(), body)
  return EvictionResult(files=files, bytes=sum(item.size for item in files))


@router.post('/cache/eviction/run')
async def run(request: fastapi.Request, session: DbSession, _manager: CacheManager) -> EvictionResult:
  """Evict now.

  Args:
    request: The current request.
    session: The database session.
    _manager: Requires `cache.manage`.

  Returns:
    The evicted files.
  """
  files, keys = await eviction.apply(session, utcnow())
  result = EvictionResult(files=files, bytes=sum(item.size for item in files))
  request.state.audit_details = {'files': len(files), 'bytes': result.bytes}
  await delete_after_commit(session, app_state.cache_storage(request), keys)
  return result


async def _project(session: DbSession, name: str) -> UpstreamProject:
  row = await session.scalar(sa.select(UpstreamProject).where(UpstreamProject.normalized_name == names.normalize(name)))
  if row is None:
    raise Problem(404, 'Not in the cache', f'no upstream project {name!r} is known')
  return row


@router.get('/cache/projects/{project}')
async def project_report(project: str, session: DbSession, _manager: CacheManager) -> ProjectReport:
  """What is in use of one upstream project: versions, licenses, advisories, requests, dependencies (D79).

  Args:
    project: The name.
    session: The database session.
    _manager: Requires `cache.manage`.

  Returns:
    The report.
  """
  row = await session.scalar(
    sa.select(UpstreamProject).where(UpstreamProject.normalized_name == names.normalize(project)).options(orm.defer(UpstreamProject.page))
  )
  if row is None:
    raise Problem(404, 'Not in the cache', f'no upstream project {project!r} is known')
  return await cache_report.report(session, row)


@router.put('/cache/projects/{project}/pin')
async def pin(project: str, body: PinRequest, session: DbSession, _manager: CacheManager) -> PinRequest:
  """Pin a project (exempt from eviction) or unpin it.

  Args:
    project: The name.
    body: Pinned or not.
    session: The database session.
    _manager: Requires `cache.manage`.

  Returns:
    The new state.
  """
  row = await _project(session, project)
  row.pinned = body.pinned
  await session.commit()
  return body


@router.delete('/cache/projects/{project}')
async def purge(project: str, request: fastapi.Request, session: DbSession, _manager: CacheManager) -> PurgeResult:
  """Remove every cached file of a project (also when pinned) and refetch its page on the next request.

  Args:
    project: The name.
    request: The current request.
    session: The database session.
    _manager: Requires `cache.manage`.

  Returns:
    The number of files removed.
  """
  row = await _project(session, project)
  count, keys = await eviction.purge(session, row)
  request.state.audit_details = {'files': count}
  await delete_after_commit(session, app_state.cache_storage(request), keys)
  return PurgeResult(files=count)
