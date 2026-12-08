"""Download statistics (D61): counted in memory per worker and written in batches (no database write per download).

Counts only: per distribution file and day, plus cache hits/misses and bytes fetched from upstream. The last
download time of local files (for retention, D58) and the last request of upstream pages (cache view, page pruning)
are written with the same flush.
"""

import asyncio
import contextlib
import dataclasses
import datetime as dt
import logging
import uuid
from collections import Counter

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.base import utcnow
from backend.db.engine import Database
from backend.db.models import CacheTrafficDaily, DistributionFile, DownloadDaily, UpstreamProject

logger = logging.getLogger(__name__)

FLUSH_INTERVAL_SECONDS = 10.0
LOCAL = 'local'
CACHE = 'cache'


@dataclasses.dataclass
class _Traffic:
  hits: int = 0
  misses: int = 0
  upstream_bytes: int = 0

  def add(self, other: '_Traffic') -> None:
    self.hits += other.hits
    self.misses += other.misses
    self.upstream_bytes += other.upstream_bytes


class DownloadCounter:
  """Buffer of download counts for one worker; `flush` writes it (upserts, so workers can share the tables).

  Args:
    database: The application database.
  """

  def __init__(self, database: Database) -> None:
    self._database = database
    self._counts: Counter[tuple[dt.date, str, str, str]] = Counter()
    self._traffic: dict[dt.date, _Traffic] = {}
    self._latest: dict[uuid.UUID, dt.datetime] = {}
    self._pages: dict[str, dt.datetime] = {}
    self._lock = asyncio.Lock()

  def record(self, source: str, project: str, filename: str, *, local_file_id: uuid.UUID | None = None) -> None:
    """Count one download of a distribution file.

    Args:
      source: `local` or `cache`.
      project: Normalized project name.
      filename: The file.
      local_file_id: Id of a local file (its last download time is updated).
    """
    now = utcnow()
    self._counts[(now.date(), source, project[:200], filename[:255])] += 1
    if local_file_id is not None:
      self._latest[local_file_id] = now

  def page_requested(self, project: str) -> None:
    """Note a request for an upstream project's page (its `last_requested_at`).

    Args:
      project: Normalized project name.
    """
    self._pages[project] = utcnow()

  def cache_hit(self) -> None:
    """Count a download served from the cache."""
    self._traffic.setdefault(utcnow().date(), _Traffic()).hits += 1

  def cache_miss(self) -> None:
    """Count a download fetched from upstream."""
    self._traffic.setdefault(utcnow().date(), _Traffic()).misses += 1

  def upstream_bytes(self, size: int) -> None:
    """Count bytes fetched from upstream.

    Args:
      size: Number of bytes.
    """
    self._traffic.setdefault(utcnow().date(), _Traffic()).upstream_bytes += size

  async def flush(self) -> None:
    """Write the buffered counts; on failure they are kept for the next attempt."""
    async with self._lock:
      counts, traffic, latest, requested = self._counts, self._traffic, self._latest, self._pages
      self._counts, self._traffic, self._latest, self._pages = Counter(), {}, {}, {}
      if not counts and not traffic and not latest and not requested:
        return
      try:
        async with self._database.session() as session:
          await _write(session, counts, traffic, latest)
          await _write_requests(session, requested)
          await session.commit()
      except SQLAlchemyError:
        logger.exception('could not write download statistics; keeping them for the next flush')
        self._counts.update(counts)
        for day, values in traffic.items():
          self._traffic.setdefault(day, _Traffic()).add(values)
        for file_id, at in latest.items():
          self._latest[file_id] = max(at, self._latest.get(file_id, at))
        for project, at in requested.items():
          self._pages[project] = max(at, self._pages.get(project, at))

  async def run(self, interval: float = FLUSH_INTERVAL_SECONDS) -> None:
    """Flush periodically until cancelled, then a last time.

    Args:
      interval: Seconds between flushes.
    """
    try:
      while True:
        await asyncio.sleep(interval)
        await self.flush()
    finally:
      with contextlib.suppress(Exception):
        await asyncio.shield(self.flush())


async def _write(
  session: AsyncSession, counts: Counter[tuple[dt.date, str, str, str]], traffic: dict[dt.date, _Traffic], latest: dict[uuid.UUID, dt.datetime]
) -> None:
  # Rows are written in sorted key order: every worker then locks them in the same order, so concurrent flushes
  # wait for each other instead of deadlocking (PostgreSQL).
  insert = postgresql.insert if session.get_bind().dialect.name == 'postgresql' else sqlite.insert
  for (day, source, project, filename), count in sorted(counts.items()):
    statement = insert(DownloadDaily).values(day=day, source=source, project=project, filename=filename, downloads=count)
    await session.execute(
      statement.on_conflict_do_update(index_elements=['day', 'source', 'project', 'filename'], set_={'downloads': DownloadDaily.downloads + count})
    )
  for day, values in sorted(traffic.items()):
    statement = insert(CacheTrafficDaily).values(day=day, hits=values.hits, misses=values.misses, upstream_bytes=values.upstream_bytes)
    await session.execute(
      statement.on_conflict_do_update(
        index_elements=['day'],
        set_={
          'hits': CacheTrafficDaily.hits + values.hits,
          'misses': CacheTrafficDaily.misses + values.misses,
          'upstream_bytes': CacheTrafficDaily.upstream_bytes + values.upstream_bytes,
        },
      )
    )
  for file_id, at in sorted(latest.items()):
    await session.execute(
      sa.update(DistributionFile)
      .where(DistributionFile.id == file_id, sa.or_(DistributionFile.last_download_at.is_(None), DistributionFile.last_download_at < at))
      .values(last_download_at=at)
    )


async def _write_requests(session: AsyncSession, requested: dict[str, dt.datetime]) -> None:
  for project, at in sorted(requested.items()):  # sorted: same lock order in every worker, see `_write`
    await session.execute(
      sa.update(UpstreamProject)
      .where(UpstreamProject.normalized_name == project, sa.or_(UpstreamProject.last_requested_at.is_(None), UpstreamProject.last_requested_at < at))
      .values(last_requested_at=at)
    )


async def prune(session: AsyncSession, older_than_days: int) -> int:
  """Delete statistics older than the retention period.

  Args:
    session: The database session (the caller commits).
    older_than_days: Days to keep.

  Returns:
    Number of rows deleted.
  """
  cutoff = utcnow().date() - dt.timedelta(days=older_than_days)
  first = await session.execute(sa.delete(DownloadDaily).where(DownloadDaily.day < cutoff))
  second = await session.execute(sa.delete(CacheTrafficDaily).where(CacheTrafficDaily.day < cutoff))
  return int(getattr(first, 'rowcount', 0) or 0) + int(getattr(second, 'rowcount', 0) or 0)
