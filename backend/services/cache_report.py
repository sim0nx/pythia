"""What is in use from upstream (D79, D80): cached versions with license, advisories, requests, yanks, dependencies.

Everything is read from what the server and `pythia cache analyse` stored; nothing here asks upstream or opens a
distribution. "In use" means: the file is stored in the cache (requested and downloaded by a client).
"""

import dataclasses
import datetime as dt
import uuid
from collections import defaultdict
from typing import Any

import pydantic
import sqlalchemy as sa
from packaging.version import InvalidVersion, Version
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import DownloadDaily, UpstreamFile, UpstreamProject
from backend.services.downloads import CACHE
from backend.upstream import osv, pages


def version_key(value: str | None) -> tuple[int, Version | str]:
  """Sort key for versions: PEP 440 order, unparsable ones last.

  Args:
    value: A version.

  Returns:
    The key.
  """
  try:
    return (0, Version(value or ''))
  except InvalidVersion:
    return (1, value or '')


@dataclasses.dataclass
class Summary:
  """One project's usage at a glance (cache overview).

  Attributes:
    versions: Cached versions, oldest first.
    licenses: License groups of the analysed cached files.
    pending: Cached files not analysed yet.
    advisories: OSV advisories affecting a cached version.
    malicious: One of them is a `MAL-*` advisory.
    yanked: Cached versions yanked upstream.
    requests: Downloads of the project's files from the cache (statistics period).
    outdated: The newest cached version is older than the newest upstream release.
  """

  versions: list[str] = dataclasses.field(default_factory=list)
  licenses: list[str] = dataclasses.field(default_factory=list)
  pending: int = 0
  advisories: int = 0
  malicious: bool = False
  yanked: int = 0
  requests: int = 0
  outdated: bool = False


def _outdated(versions: list[str], latest: str | None) -> bool:
  if not versions or latest is None:
    return False
  try:
    return Version(latest) > Version(versions[-1])
  except InvalidVersion:
    return False


async def _requests_by_project(session: AsyncSession) -> dict[str, int]:
  query = sa.select(DownloadDaily.project, sa.func.sum(DownloadDaily.downloads)).where(DownloadDaily.source == CACHE).group_by(DownloadDaily.project)
  return {project: int(total or 0) for project, total in await session.execute(query)}


async def summaries(session: AsyncSession, projects: list[UpstreamProject]) -> dict[uuid.UUID, Summary]:
  """Usage summaries of projects.

  Args:
    session: The database session.
    projects: The projects (their pages need not be loaded).

  Returns:
    A summary per project id.
  """
  result = {project.id: Summary() for project in projects}
  versions: dict[uuid.UUID, set[str]] = defaultdict(set)
  licenses: dict[uuid.UUID, set[str]] = defaultdict(set)
  yanked: dict[uuid.UUID, set[str]] = defaultdict(set)
  query = sa.select(UpstreamFile.project_id, UpstreamFile.version, UpstreamFile.license, UpstreamFile.analysed_at, UpstreamFile.yanked).where(
    UpstreamFile.cached_at.is_not(None)
  )
  for project_id, version, license_group, analysed_at, is_yanked in await session.execute(query):
    summary = result.get(project_id)
    if summary is None:
      continue
    if version is not None:
      versions[project_id].add(version)
      if is_yanked:
        yanked[project_id].add(version)
    if analysed_at is None:
      summary.pending += 1
    elif license_group is not None:
      licenses[project_id].add(license_group)
  requests = await _requests_by_project(session)
  by_name = {project.normalized_name: project for project in projects if project.id in versions}
  advisories = await osv.advisories_for_many(session, sorted(by_name))
  for project in projects:
    summary = result[project.id]
    summary.versions = sorted(versions.get(project.id, ()), key=version_key)
    summary.licenses = sorted(licenses.get(project.id, ()))
    summary.yanked = len(yanked.get(project.id, ()))
    summary.requests = requests.get(project.normalized_name, 0)
    summary.outdated = _outdated(summary.versions, project.latest_version)
    affecting = [advisory for advisory in advisories.get(project.normalized_name, []) if any(advisory.affects(item) for item in summary.versions)]
    summary.advisories = len({advisory.id for advisory in affecting})
    summary.malicious = any(advisory.malicious for advisory in affecting)
  return result


# --- one project ---------------------------------------------------------------------------------------------------


class CachedFile(pydantic.BaseModel):
  """A cached file of a version.

  Attributes:
    filename: Filename.
    size: Size on disk.
    cached_at: First stored.
    last_download_at: Last download.
    requires_python: Requires-Python.
    yanked: Yanked upstream.
    yanked_reason: Reason of the yank.
    license: License group; None until analysed.
    requests: Downloads from the cache (statistics period).
  """

  filename: str
  size: int | None
  cached_at: dt.datetime | None
  last_download_at: dt.datetime | None
  requires_python: str | None
  yanked: bool
  yanked_reason: str | None
  license: str | None
  requests: int


class Advisory(pydantic.BaseModel):
  """An OSV advisory affecting a version.

  Attributes:
    id: OSV id.
    summary: Summary.
    aliases: Other ids (CVE, ...).
    malicious: A `MAL-*` advisory.
  """

  id: str
  summary: str | None
  aliases: list[str]
  malicious: bool


class CachedVersion(pydantic.BaseModel):
  """A version in use.

  Attributes:
    version: The version.
    files: Its cached files.
    licenses: License groups of its analysed files.
    license_raw: Declared license values (of the first analysed file).
    summary: Summary from the core metadata.
    requires_python: Requires-Python values of its files.
    requests: Downloads of its files from the cache.
    size: Size of its files.
    yanked: A file of it is yanked upstream.
    advisories: OSV advisories affecting it.
    first_cached_at: First file stored.
    last_download_at: Last download of a file.
  """

  version: str
  files: list[CachedFile]
  licenses: list[str]
  license_raw: dict[str, Any] | None
  summary: str | None
  requires_python: list[str]
  requests: int
  size: int
  yanked: bool
  advisories: list[Advisory]
  first_cached_at: dt.datetime | None
  last_download_at: dt.datetime | None


class Dependency(pydantic.BaseModel):
  """A link between two projects (from Requires-Dist).

  Attributes:
    name: The other project.
    optional: Only with an extra.
    cached: The other project has files in the cache.
  """

  name: str
  optional: bool
  cached: bool


class ProjectReport(pydantic.BaseModel):
  """What is in use of one upstream project.

  Attributes:
    name: Normalized name.
    status: Upstream status marker.
    latest_version: Newest upstream release.
    outdated: The newest cached version is older.
    versions: Cached versions, newest first.
    dependencies: What its cached versions require.
    dependents: Cached projects that require it.
    pending: Cached files not analysed yet.
  """

  name: str
  status: str | None
  latest_version: str | None
  outdated: bool
  versions: list[CachedVersion]
  dependencies: list[Dependency]
  dependents: list[Dependency]
  pending: int


def _merge(target: dict[str, bool], requires: list[dict[str, Any]]) -> None:
  for item in requires:
    name = str(item['name'])
    target[name] = target.get(name, True) and bool(item.get('optional'))


async def report(session: AsyncSession, project: UpstreamProject) -> ProjectReport:
  """The usage report of one project.

  Args:
    session: The database session.
    project: The project.

  Returns:
    The report.
  """
  rows = list(await session.scalars(sa.select(UpstreamFile).where(UpstreamFile.project_id == project.id, UpstreamFile.cached_at.is_not(None))))
  counts_query = (
    sa.select(DownloadDaily.filename, sa.func.sum(DownloadDaily.downloads))
    .where(DownloadDaily.source == CACHE, DownloadDaily.project == project.normalized_name)
    .group_by(DownloadDaily.filename)
  )
  counts = {filename: int(total or 0) for filename, total in await session.execute(counts_query)}
  advisories = await osv.advisories_for(session, project.normalized_name)
  by_version: dict[str, list[UpstreamFile]] = defaultdict(list)
  for row in rows:
    by_version[row.version or pages.version_of(row.filename) or '?'].append(row)
  versions: list[CachedVersion] = []
  dependencies: dict[str, bool] = {}
  for version, files in sorted(by_version.items(), key=lambda item: version_key(item[0]), reverse=True):
    analysed = [row for row in files if row.analysed_at is not None]
    for row in analysed:
      _merge(dependencies, row.requires or [])
    versions.append(
      CachedVersion(
        version=version,
        files=[
          CachedFile(
            filename=row.filename,
            size=row.cached_size,
            cached_at=row.cached_at,
            last_download_at=row.last_download_at,
            requires_python=row.requires_python,
            yanked=row.yanked,
            yanked_reason=row.yanked_reason,
            license=row.license if row.analysed_at is not None else None,
            requests=counts.get(row.filename, 0),
          )
          for row in sorted(files, key=lambda row: row.filename)
        ],
        licenses=sorted({row.license for row in analysed if row.license is not None}),
        license_raw=next((row.license_raw for row in analysed if row.license_raw is not None), None),
        summary=next((row.summary for row in analysed if row.summary is not None), None),
        requires_python=sorted({row.requires_python for row in files if row.requires_python is not None}),
        requests=sum(counts.get(row.filename, 0) for row in files),
        size=sum(row.cached_size or 0 for row in files),
        yanked=any(row.yanked for row in files),
        advisories=[Advisory(id=item.id, summary=item.summary, aliases=item.aliases, malicious=item.malicious) for item in advisories if item.affects(version)],
        first_cached_at=min((row.cached_at for row in files if row.cached_at is not None), default=None),
        last_download_at=max((row.last_download_at for row in files if row.last_download_at is not None), default=None),
      )
    )
  in_use = await _projects_in_use(session)
  dependents: dict[str, bool] = {}
  query = (
    sa.select(UpstreamProject.normalized_name, UpstreamFile.requires)
    .join(UpstreamProject, UpstreamProject.id == UpstreamFile.project_id)
    .where(UpstreamFile.cached_at.is_not(None), UpstreamFile.analysed_at.is_not(None), UpstreamProject.id != project.id)
  )
  for name, requires in await session.execute(query):
    _merge(dependents, [{'name': name, 'optional': item.get('optional')} for item in requires or [] if item.get('name') == project.normalized_name])
  cached_versions = sorted(by_version, key=version_key)
  return ProjectReport(
    name=project.normalized_name,
    status=project.status,
    latest_version=project.latest_version,
    outdated=_outdated(cached_versions, project.latest_version),
    versions=versions,
    dependencies=[Dependency(name=name, optional=optional, cached=name in in_use) for name, optional in sorted(dependencies.items())],
    dependents=[Dependency(name=name, optional=optional, cached=True) for name, optional in sorted(dependents.items())],
    pending=sum(1 for row in rows if row.analysed_at is None),
  )


async def _projects_in_use(session: AsyncSession) -> set[str]:
  query = (
    sa.select(UpstreamProject.normalized_name)
    .join(UpstreamFile, UpstreamFile.project_id == UpstreamProject.id)
    .where(UpstreamFile.cached_at.is_not(None))
    .distinct()
  )
  return set(await session.scalars(query))
