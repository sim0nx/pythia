"""Upstream project pages: cached in the database, refreshed after the TTL, served stale while upstream is down.

Offline mode (D4): an outdated copy is served when upstream cannot be reached. Also the policy view of a page (D15,
D54-D57) and the name check of new local projects (D23, D53).
"""

import asyncio
import dataclasses
import datetime as dt
import uuid
import weakref
from typing import Any, cast

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession
from uuid_utils.compat import uuid7

from backend.db.base import utcnow
from backend.db.models import UpstreamFile, UpstreamProject
from backend.index import names
from backend.upstream import osv, pages
from backend.upstream.client import UpstreamClient, UpstreamUnavailableError
from backend.upstream.config import UpstreamConfig, UpstreamPolicy

# one refresh per project at a time in this process; waiters reuse the result
_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()


@dataclasses.dataclass(frozen=True)
class Lookup:
  """What is known about an upstream project.

  Attributes:
    row: The stored page (None if upstream never answered for this name, or the name is invalid).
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


# columns of `upstream_file` taken from the page entry


def _file_values(entry: dict[str, Any]) -> dict[str, Any]:
  current = pages.current(entry)
  return {
    'url': current['url'],
    'version': current['version'],
    'upload_time': pages.upload_time(current['upload_time']),
    'metadata_sha256': current['metadata_sha256'],
    'has_metadata': bool(current['has_metadata']) or current['metadata_sha256'] is not None,
    'provenance_url': current['provenance'],
    'yanked': current['yanked'] is not False,
    'yanked_reason': current['yanked'][:1000] if isinstance(current['yanked'], str) and current['yanked'] else None,
    'requires_python': current['requires_python'][:500] if current['requires_python'] else None,
  }


async def _refresh_rows(session: AsyncSession, project_id: uuid.UUID, page: dict[str, Any]) -> None:
  """Update the file rows a project already has (files requested before, D74) from its new page.

  Files that were never requested have no row, so a refresh writes at most a handful of rows.

  Args:
    session: The database session.
    project_id: The upstream project.
    page: Its new page.
  """
  rows = list(await session.scalars(sa.select(UpstreamFile).where(UpstreamFile.project_id == project_id)))
  if not rows:
    return
  entries = {(entry['hashes']['sha256'], entry['filename']): entry for entry in page['files']}
  for row in rows:
    entry = entries.get((row.sha256, row.filename))
    if entry is None:
      continue  # no longer listed upstream; a cached copy stays until it is evicted
    for name, value in _file_values(entry).items():
      if getattr(row, name) != value:
        setattr(row, name, value)


async def file_row(session: AsyncSession, project: UpstreamProject, sha256: str, filename: str) -> UpstreamFile | None:
  """The row of a file of an upstream project, created from the stored page on its first request (D74).

  Only requested files get a row; a page lists every file of every version, most of which nobody downloads.

  Args:
    session: The database session.
    project: The upstream project (its page may be deferred; it is loaded only when the row is created).
    sha256: The file's SHA-256.
    filename: The filename.

  Returns:
    The row, or None if the project's page does not list the file.
  """
  query = sa.select(UpstreamFile).where(UpstreamFile.sha256 == sha256, UpstreamFile.filename == filename)
  row = await session.scalar(query)
  if row is not None and row.project_id == project.id:
    return row
  page = await session.scalar(sa.select(UpstreamProject.page).where(UpstreamProject.id == project.id))
  files = page.get('files', []) if isinstance(page, dict) else []
  entry = next((item for item in files if item['filename'] == filename and item['hashes']['sha256'] == sha256), None)
  if entry is None:
    return None
  values = {'project_id': project.id} | _file_values(entry)
  if row is None:
    # concurrent first requests for the same file: the unique (sha256, filename) key keeps one row
    insert = postgresql.insert if session.get_bind().dialect.name == 'postgresql' else sqlite.insert
    table = cast('sa.Table', UpstreamFile.__table__)
    await session.execute(
      insert(table).values(id=uuid7(), sha256=sha256, filename=filename, **values).on_conflict_do_nothing(index_elements=['sha256', 'filename'])
    )
    row = await session.scalar(query.execution_options(populate_existing=True))
    if row is None:
      return None
  # also a file listed by another project's page before (renamed projects): it now belongs to this one
  for name, value in values.items():
    if getattr(row, name) != value:
      setattr(row, name, value)
  return row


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
  if not names.is_valid(name):  # never asked upstream nor stored: such a project cannot exist
    return Lookup(None, stale=False)
  now = utcnow()
  row = await _row(session, name)
  if row is not None and _fresh(row, config, now):
    return Lookup(row, stale=False)
  lock = _locks.get(name)
  if lock is None:
    lock = _locks[name] = asyncio.Lock()
  # the wait lasts as long as another request's upstream fetch: hand the pooled connection back first, or concurrent
  # requests for one stale page each hold a connection until the pool runs dry
  await session.commit()
  async with lock:
    row = await _row(session, name)
    if row is not None and _fresh(row, config, now):
      return Lookup(row, stale=False)
    # no write transaction may stay open while upstream is asked (SQLite: it would block every other writer); the
    # request may have flushed small changes already (e.g. an API key's last use)
    await session.commit()
    try:
      result = await client.fetch_page(config, name, row.etag if row is not None and row.found else None)
    except UpstreamUnavailableError:
      if row is None:
        raise
      return Lookup(row, stale=True)
    # from here on the transaction only writes: one row for the page (D74), plus the few files requested before
    known = row is not None
    if row is None:
      row = UpstreamProject(normalized_name=name, found=False, fetched_at=now)
      session.add(row)
    row.fetched_at = utcnow()
    if result.status == 'ok' and result.page is not None:
      row.found, row.page, row.etag = True, result.page, result.etag
      row.status, row.latest_version = result.page['status'], result.page.get('latest')
      if known:
        await _refresh_rows(session, row.id, result.page)
    elif result.status == 'not_found':
      row.found, row.page, row.etag, row.status, row.latest_version = False, None, None, None, None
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
  entries = [pages.current(entry) for entry in page['files']]
  if not policy.min_age_days and not malicious:
    # no per-file policy: the stored page as it is (the common case; no per-file work beyond the list)
    files = [] if quarantined else [FileView(entry, entry['version']) for entry in entries]
    return PageView(name=row.normalized_name, status=page['status'], status_reason=page['status_reason'], versions=list(page['versions']), files=files)
  visible: list[FileView] = []
  hidden_versions: set[str] = set()
  shown_versions: set[str] = set()
  for entry in entries:
    version = entry['version']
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
