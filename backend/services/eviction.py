"""Upstream cache eviction (D5): optional size cap (least recently downloaded first) and "not downloaded for N days".

A cached file goes when **either** rule says so (the size cap is a hard limit). Pinned projects are exempt; their
files still count towards the size. Evicted files are fetched again on the next request. `plan` is pure.
"""

import dataclasses
import datetime as dt
import enum
import uuid
from typing import Annotated

import pydantic
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import UpstreamFile, UpstreamProject
from backend.services import stored_settings

SETTING = 'cache_eviction'
MB = 1024 * 1024
SIDE_FILES = ('.metadata', '.provenance')


class EvictionRules(pydantic.BaseModel):
  """The eviction rules; None = rule not set.

  Attributes:
    model_config: Unknown fields are refused.
    max_size_mb: Size cap of the cached distribution files.
    unused_days: Evict files not downloaded for N days (never downloaded: counted from caching).
  """

  model_config = pydantic.ConfigDict(extra='forbid')

  max_size_mb: Annotated[int, pydantic.Field(ge=1, le=1024 * 1024 * 1024)] | None = None
  unused_days: Annotated[int, pydantic.Field(ge=1, le=36500)] | None = None

  @property
  def active(self) -> bool:
    """True if at least one rule is set.

    Returns:
      Whether the rules can evict anything.
    """
    return self.max_size_mb is not None or self.unused_days is not None


class EvictionReason(enum.StrEnum):
  """Why a file is evicted.

  Attributes:
    SIZE: The cache is over its size cap and the file is among the least recently downloaded.
    UNUSED: Not downloaded for the configured time.
  """

  SIZE = 'size'
  UNUSED = 'unused'


@dataclasses.dataclass(frozen=True)
class CachedFile:
  """A file in the cache.

  Attributes:
    id: The upstream file row.
    project: Normalized project name.
    filename: The file.
    sha256: Its digest.
    size: Bytes.
    cached_at: When it was stored.
    last_download_at: Latest download.
    pinned: The project is pinned.
  """

  id: uuid.UUID
  project: str
  filename: str
  sha256: str
  size: int
  cached_at: dt.datetime
  last_download_at: dt.datetime | None
  pinned: bool

  @property
  def last_used(self) -> dt.datetime:
    """Latest download, or when it was cached.

    Returns:
      The time.
    """
    return self.last_download_at or self.cached_at


class EvictionCandidate(pydantic.BaseModel):
  """A file the rules evict, and why.

  Attributes:
    project: Normalized project name.
    filename: The file.
    size: Bytes freed.
    cached_at: When it was stored.
    last_download_at: Latest download.
    reasons: Why.
  """

  project: str
  filename: str
  size: int
  cached_at: dt.datetime
  last_download_at: dt.datetime | None
  reasons: list[EvictionReason]


def plan(files: list[CachedFile], rules: EvictionRules, now: dt.datetime) -> list[tuple[CachedFile, list[EvictionReason]]]:
  """The files the rules evict (pure: no I/O), least recently used first.

  Args:
    files: Every cached file.
    rules: The rules.
    now: Current time.

  Returns:
    The files with their reasons.
  """
  if not rules.active:
    return []
  eligible = sorted((item for item in files if not item.pinned), key=lambda item: (item.last_used, item.filename))
  reasons: dict[uuid.UUID, list[EvictionReason]] = {}
  if rules.unused_days is not None:
    cutoff = now - dt.timedelta(days=rules.unused_days)
    for item in eligible:
      if item.last_used < cutoff:
        reasons[item.id] = [EvictionReason.UNUSED]
  if rules.max_size_mb is not None:
    total = sum(item.size for item in files) - sum(item.size for item in eligible if item.id in reasons)
    for item in eligible:
      if total <= rules.max_size_mb * MB:
        break
      if item.id not in reasons:
        reasons[item.id] = [EvictionReason.SIZE]
        total -= item.size
  return [(item, reasons[item.id]) for item in eligible if item.id in reasons]


def storage_keys(sha256: str, filename: str) -> list[str]:
  """Storage keys of a cached file and its side files (core metadata, provenance).

  Args:
    sha256: The file's digest.
    filename: The file.

  Returns:
    The keys.
  """
  key = f'{sha256[:2]}/{sha256}/{filename}'
  return [key, *(f'{key}{suffix}' for suffix in SIDE_FILES)]


async def load_rules(session: AsyncSession) -> EvictionRules:
  """The stored rules (none set = keep everything).

  Args:
    session: The database session.

  Returns:
    The rules.
  """
  return EvictionRules.model_validate(await stored_settings.load(session, SETTING))


async def store_rules(session: AsyncSession, rules: EvictionRules) -> None:
  """Save the rules.

  Args:
    session: The database session.
    rules: The rules.
  """
  await stored_settings.store(session, SETTING, rules.model_dump(mode='json'))


async def cached_files(session: AsyncSession) -> list[CachedFile]:
  """Every file in the cache.

  Args:
    session: The database session.

  Returns:
    The files.
  """
  query = (
    sa.select(UpstreamFile, UpstreamProject.normalized_name, UpstreamProject.pinned)
    .join(UpstreamProject, UpstreamFile.project_id == UpstreamProject.id)
    .where(UpstreamFile.cached_at.is_not(None))
  )
  result = []
  for row, project, pinned in await session.execute(query):
    if row.cached_at is not None:
      result.append(CachedFile(row.id, project, row.filename, row.sha256, row.cached_size or 0, row.cached_at, row.last_download_at, pinned))
  return result


def _candidate(item: CachedFile, reasons: list[EvictionReason]) -> EvictionCandidate:
  return EvictionCandidate(
    project=item.project, filename=item.filename, size=item.size, cached_at=item.cached_at, last_download_at=item.last_download_at, reasons=reasons
  )


async def preview(session: AsyncSession, now: dt.datetime, rules: EvictionRules | None = None) -> list[EvictionCandidate]:
  """What the rules (default: the stored ones) would evict now.

  Args:
    session: The database session.
    now: Current time.
    rules: Rules to try instead of the stored ones.

  Returns:
    The candidates, least recently used first.
  """
  rules = rules if rules is not None else await load_rules(session)
  return [_candidate(item, reasons) for item, reasons in plan(await cached_files(session), rules, now)]


async def _forget(session: AsyncSession, ids: list[uuid.UUID]) -> None:
  # only requested files have a row (D74): an evicted file's row goes with it; a new request creates it again
  for start in range(0, len(ids), 500):
    await session.execute(sa.delete(UpstreamFile).where(UpstreamFile.id.in_(ids[start : start + 500])))


async def apply(session: AsyncSession, now: dt.datetime) -> tuple[list[EvictionCandidate], list[str]]:
  """Evict what the stored rules allow (in the caller's transaction).

  Args:
    session: The database session.
    now: Current time.

  Returns:
    The evicted files and the storage keys to delete once the transaction is committed.
  """
  planned = plan(await cached_files(session), await load_rules(session), now)
  await _forget(session, [item.id for item, _ in planned])
  keys = [key for item, _ in planned for key in storage_keys(item.sha256, item.filename)]
  return [_candidate(item, reasons) for item, reasons in planned], keys


async def purge(session: AsyncSession, project: UpstreamProject) -> tuple[int, list[str]]:
  """Remove every cached file of a project (also when pinned); its page is fetched again on the next request.

  Args:
    session: The database session.
    project: The upstream project.

  Returns:
    Number of cached distribution files removed and the storage keys to delete once the transaction is committed.
  """
  rows = list(await session.scalars(sa.select(UpstreamFile).where(UpstreamFile.project_id == project.id)))
  cached = [row.id for row in rows if row.cached_at is not None]
  await _forget(session, [row.id for row in rows])
  project.fetched_at = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
  project.etag = None
  return len(cached), [key for row in rows for key in storage_keys(row.sha256, row.filename)]
