"""Upstream project pages: cached in the database, refreshed after the TTL, served stale while upstream is down.

Offline mode (D4): an outdated copy is served when upstream cannot be reached. Also the policy view of a page (D15,
D54-D57) and the name check of new local projects (D23, D53).
"""

import asyncio
import dataclasses
import datetime as dt
import weakref
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.base import utcnow
from backend.db.models import UpstreamFile, UpstreamProject
from backend.upstream import osv, pages
from backend.upstream.client import UpstreamClient, UpstreamUnavailableError
from backend.upstream.config import UpstreamConfig, UpstreamPolicy

# one refresh per project at a time in this process; waiters reuse the result
_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()


@dataclasses.dataclass(frozen=True)
class Lookup:
  """What is known about an upstream project.

  Attributes:
    row: The stored page (None if upstream never answered for this name).
    stale: Upstream was unreachable; the stored state is older than the TTL.
  """

  row: UpstreamProject | None
  stale: bool

  @property
  def found(self) -> bool:
    """Whether upstream has the project (as far as known).

    Returns:
      True if a page is stored.
    """
    return self.row is not None and self.row.found


def _fresh(row: UpstreamProject, config: UpstreamConfig, now: dt.datetime) -> bool:
  return now - row.fetched_at < dt.timedelta(seconds=config.page_ttl_seconds)


async def _row(session: AsyncSession, name: str) -> UpstreamProject | None:
  return await session.scalar(sa.select(UpstreamProject).where(UpstreamProject.normalized_name == name).execution_options(populate_existing=True))


async def _sync_files(session: AsyncSession, project: UpstreamProject, page: dict[str, Any]) -> None:
  existing = {(row.sha256, row.filename): row for row in (await session.scalars(sa.select(UpstreamFile).where(UpstreamFile.project_id == project.id))).all()}
  for entry in page['files']:
    key = (entry['hashes']['sha256'], entry['filename'])
    row = existing.get(key)
    if row is None:
      # the same file may be listed by another project's page (renamed projects); the unique key prevents duplicates
      claimed = await session.scalar(sa.select(UpstreamFile).where(UpstreamFile.sha256 == key[0], UpstreamFile.filename == key[1]))
      row = claimed or UpstreamFile(sha256=key[0], filename=key[1])
      if claimed is None:
        session.add(row)
    row.project_id = project.id
    row.url = entry['url']
    row.version = pages.version_of(entry['filename'])
    row.upload_time = pages.upload_time(entry['upload_time'])
    row.metadata_sha256 = entry['metadata_sha256']
    row.provenance_url = entry['provenance']
  await session.flush()


async def lookup(session: AsyncSession, client: UpstreamClient, config: UpstreamConfig, name: str) -> Lookup:
  """The upstream page of a project: stored copy while fresh, else asked (conditionally) from upstream.

  Commits the session when it stores a new state (so concurrent requests see it).

  Args:
    session: The database session.
    client: The upstream client.
    config: Upstream configuration.
    name: Normalized project name.

  Returns:
    The lookup result.

  Raises:
    UpstreamUnavailableError: If upstream cannot be reached and nothing is stored for the name.
  """
  now = utcnow()
  row = await _row(session, name)
  if row is not None and _fresh(row, config, now):
    return Lookup(row, stale=False)
  lock = _locks.get(name)
  if lock is None:
    lock = _locks[name] = asyncio.Lock()
  async with lock:
    row = await _row(session, name)
    if row is not None and _fresh(row, config, now):
      return Lookup(row, stale=False)
    try:
      result = await client.fetch_page(config, name, row.etag if row is not None and row.found else None)
    except UpstreamUnavailableError:
      if row is None:
        raise
      return Lookup(row, stale=True)
    if row is None:
      row = UpstreamProject(normalized_name=name, found=False, fetched_at=now)
      session.add(row)
    row.fetched_at = utcnow()
    if result.status == 'ok' and result.page is not None:
      row.found, row.page, row.etag = True, result.page, result.etag
      await session.flush()
      await _sync_files(session, row, result.page)
    elif result.status == 'not_found':
      row.found, row.page, row.etag = False, None, None
    await session.commit()
    return Lookup(row, stale=False)


async def exists_upstream(session: AsyncSession, client: UpstreamClient, config: UpstreamConfig, name: str) -> bool:
  """Whether upstream has a project, for the name check of new local projects (D23).

  Args:
    session: The database session.
    client: The upstream client.
    config: Upstream configuration.
    name: Normalized project name.

  Returns:
    True if upstream has it.

  Raises:
    UpstreamUnavailableError: If upstream cannot be reached and only an outdated "not found" is known (D53: fail closed).
  """
  result = await lookup(session, client, config, name)
  if result.stale and not result.found:
    raise UpstreamUnavailableError('upstream unreachable')
  return result.found


# --- policy view -----------------------------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class FileView:
  """A file of an upstream page as served to clients.

  Attributes:
    entry: The parsed page entry.
    version: Version from the filename, if known.
  """

  entry: dict[str, Any]
  version: str | None


@dataclasses.dataclass(frozen=True)
class PageView:
  """An upstream page after policies.

  Attributes:
    name: Normalized name.
    status: Upstream status marker (always mirrored, D54).
    status_reason: Reason.
    versions: Versions (those hidden entirely by a policy are left out).
    files: Visible files (none for quarantined projects).
  """

  name: str
  status: str
  status_reason: str | None
  versions: list[str]
  files: list[FileView]


def file_hidden(version: str | None, upload_time: dt.datetime | None, policy: UpstreamPolicy, malicious: list[osv.Affecting], now: dt.datetime) -> bool:
  """Whether a policy hides a file (minimum age, malicious release).

  Args:
    version: The file's version.
    upload_time: Its upload time.
    policy: The policies.
    malicious: `MAL-*` advisories of the project (empty unless hiding is on).
    now: Current time.

  Returns:
    True if hidden.
  """
  if policy.min_age_days and upload_time is not None and now - upload_time < dt.timedelta(days=policy.min_age_days):
    return True
  return version is not None and any(advisory.affects(version) for advisory in malicious)


async def malicious_advisories(session: AsyncSession, policy: UpstreamPolicy, name: str) -> list[osv.Affecting]:
  """`MAL-*` advisories of a project, if the policy hides malicious releases (D57).

  Args:
    session: The database session.
    policy: The policies.
    name: Normalized project name.

  Returns:
    The advisories (empty when hiding is off).
  """
  if not policy.hide_malicious:
    return []
  return [advisory for advisory in await osv.advisories_for(session, name) if advisory.malicious]


async def page_view(session: AsyncSession, row: UpstreamProject, policy: UpstreamPolicy) -> PageView:
  """Apply the policies to a stored page.

  Args:
    session: The database session.
    row: The stored page (found).
    policy: The policies.

  Returns:
    The page as served.
  """
  page: dict[str, Any] = row.page
  now = utcnow()
  malicious = await malicious_advisories(session, policy, row.normalized_name)
  quarantined = page['status'] == 'quarantined'
  visible: list[FileView] = []
  hidden_versions: set[str] = set()
  shown_versions: set[str] = set()
  for entry in page['files']:
    version = pages.version_of(entry['filename'])
    if file_hidden(version, pages.upload_time(entry['upload_time']), policy, malicious, now):
      if version is not None:
        hidden_versions.add(version)
      continue
    if version is not None:
      shown_versions.add(version)
    if not quarantined:
      visible.append(FileView(entry, version))
  versions = [version for version in page['versions'] if version not in hidden_versions - shown_versions]
  return PageView(name=row.normalized_name, status=page['status'], status_reason=page['status_reason'], versions=versions, files=visible)
