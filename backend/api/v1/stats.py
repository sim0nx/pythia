"""Statistics (D61): contents, downloads per day (local and cached), cache traffic, top projects. Counts only."""

import datetime as dt
from typing import Annotated

import fastapi
import pydantic
import sqlalchemy as sa

from backend.api.reader import IndexViewer
from backend.auth.principal import CurrentPrincipal
from backend.db.base import utcnow
from backend.db.engine import DbSession
from backend.db.models import CacheTrafficDaily, DistributionFile, DownloadDaily, Project, Release, UpstreamFile
from backend.index import names
from backend.services.downloads import CACHE, LOCAL

router = fastapi.APIRouter(tags=['statistics'])

Days = Annotated[int, fastapi.Query(ge=1, le=366)]


class DayDownloads(pydantic.BaseModel):
  """Downloads on one day.

  Attributes:
    day: The day (UTC).
    local: Downloads of uploaded files.
    cache: Downloads of upstream files.
  """

  day: dt.date
  local: int = 0
  cache: int = 0


class DayTraffic(pydantic.BaseModel):
  """Cache traffic on one day.

  Attributes:
    day: The day (UTC).
    hits: Served from the cache.
    misses: Fetched from upstream.
    upstream_bytes: Bytes fetched from upstream.
  """

  day: dt.date
  hits: int = 0
  misses: int = 0
  upstream_bytes: int = 0


class TopProject(pydantic.BaseModel):
  """A frequently downloaded project.

  Attributes:
    source: `local` or `cache`.
    project: Normalized name.
    downloads: Downloads in the period.
  """

  source: str
  project: str
  downloads: int


class Contents(pydantic.BaseModel):
  """What the index holds.

  Attributes:
    projects: Local projects.
    releases: Local releases.
    files: Local files.
    bytes: Size of local files.
    cached_files: Cached upstream files.
    cached_bytes: Their size.
  """

  projects: int
  releases: int
  files: int
  bytes: int
  cached_files: int
  cached_bytes: int


class Overview(pydantic.BaseModel):
  """Instance statistics over `days` days (every day present, zeros included).

  Attributes:
    days: Period length.
    contents: Current contents.
    downloads: Downloads per day.
    traffic: Cache traffic per day.
    top_projects: Most downloaded projects.
  """

  days: int
  contents: Contents
  downloads: list[DayDownloads]
  traffic: list[DayTraffic]
  top_projects: list[TopProject]


class TopFile(pydantic.BaseModel):
  """A frequently downloaded file.

  Attributes:
    filename: The file.
    downloads: Downloads in the period.
  """

  filename: str
  downloads: int


class ProjectStats(pydantic.BaseModel):
  """Downloads of one project over `days` days.

  Attributes:
    project: Normalized name.
    days: Period length.
    total: Downloads in the period.
    downloads: Downloads per day.
    files: Most downloaded files.
  """

  project: str
  days: int
  total: int
  downloads: list[DayDownloads]
  files: list[TopFile]


def _period(days: int) -> list[dt.date]:
  today = utcnow().date()
  return [today - dt.timedelta(days=offset) for offset in range(days - 1, -1, -1)]


async def _downloads_per_day(session: DbSession, period: list[dt.date], project: str | None = None) -> list[DayDownloads]:
  query = sa.select(DownloadDaily.day, DownloadDaily.source, sa.func.sum(DownloadDaily.downloads)).where(DownloadDaily.day >= period[0])
  if project is not None:
    query = query.where(DownloadDaily.project == project)
  result = {day: DayDownloads(day=day) for day in period}
  for day, source, count in await session.execute(query.group_by(DownloadDaily.day, DownloadDaily.source)):
    entry = result.get(day)
    if entry is not None and source in {LOCAL, CACHE}:
      setattr(entry, source, int(count))
  return list(result.values())


@router.get('/stats/overview')
async def overview(session: DbSession, _principal: CurrentPrincipal, days: Days = 30) -> Overview:
  """Instance statistics (signed-in users).

  Args:
    session: The database session.
    _principal: Any signed-in caller.
    days: Period length.

  Returns:
    The statistics.
  """
  period = _period(days)
  local = (
    await session.execute(
      sa.select(sa.func.count(sa.distinct(Release.id)), sa.func.count(DistributionFile.id), sa.func.coalesce(sa.func.sum(DistributionFile.size), 0))
      .select_from(Release)
      .outerjoin(DistributionFile, DistributionFile.release_id == Release.id)
    )
  ).one()
  cached = (
    await session.execute(
      sa.select(sa.func.count(UpstreamFile.id), sa.func.coalesce(sa.func.sum(UpstreamFile.cached_size), 0)).where(UpstreamFile.cached_at.is_not(None))
    )
  ).one()
  contents = Contents(
    projects=await session.scalar(sa.select(sa.func.count(Project.id))) or 0,
    releases=int(local[0]),
    files=int(local[1]),
    bytes=int(local[2]),
    cached_files=int(cached[0]),
    cached_bytes=int(cached[1] or 0),
  )
  traffic = {day: DayTraffic(day=day) for day in period}
  for row in await session.scalars(sa.select(CacheTrafficDaily).where(CacheTrafficDaily.day >= period[0])):
    if row.day in traffic:
      traffic[row.day] = DayTraffic(day=row.day, hits=row.hits, misses=row.misses, upstream_bytes=row.upstream_bytes)
  total = sa.func.sum(DownloadDaily.downloads)
  top = await session.execute(
    sa.select(DownloadDaily.source, DownloadDaily.project, total)
    .where(DownloadDaily.day >= period[0])
    .group_by(DownloadDaily.source, DownloadDaily.project)
    .order_by(total.desc(), DownloadDaily.project)
    .limit(10)
  )
  return Overview(
    days=days,
    contents=contents,
    downloads=await _downloads_per_day(session, period),
    traffic=list(traffic.values()),
    top_projects=[TopProject(source=source, project=project, downloads=int(count)) for source, project, count in top],
  )


@router.get('/stats/projects/{project}')
async def project_stats(project: str, session: DbSession, _viewer: IndexViewer, days: Days = 30) -> ProjectStats:
  """Downloads of one project, local or cached (whoever may read the index).

  Args:
    project: The name.
    session: The database session.
    _viewer: Read access check.
    days: Period length.

  Returns:
    The statistics.
  """
  normalized = names.normalize(project)
  period = _period(days)
  per_day = await _downloads_per_day(session, period, normalized)
  total = sa.func.sum(DownloadDaily.downloads)
  files = await session.execute(
    sa.select(DownloadDaily.filename, total)
    .where(DownloadDaily.day >= period[0], DownloadDaily.project == normalized)
    .group_by(DownloadDaily.filename)
    .order_by(total.desc(), DownloadDaily.filename)
    .limit(20)
  )
  return ProjectStats(
    project=normalized,
    days=days,
    total=sum(item.local + item.cache for item in per_day),
    downloads=per_day,
    files=[TopFile(filename=filename, downloads=int(count)) for filename, count in files],
  )
