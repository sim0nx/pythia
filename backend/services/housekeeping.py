"""`pythia prune`: expired authentication state and upstream pages nobody asks for any more."""

import datetime as dt

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.throttle import FORGET_AFTER
from backend.db.base import utcnow
from backend.db.models import LoginThrottle, OidcLoginState, UpstreamFile, UpstreamProject, UserSession
from backend.services import eviction


def _rowcount(result: object) -> int:
  return int(getattr(result, 'rowcount', 0) or 0)


async def prune_auth_state(session: AsyncSession) -> dict[str, int]:
  """Delete expired or revoked sessions, stale throttle entries and expired OIDC login states.

  Args:
    session: The database session (the caller commits).

  Returns:
    Deleted rows per table.
  """
  now = utcnow()
  sessions = await session.execute(sa.delete(UserSession).where(sa.or_(UserSession.expires_at < now, UserSession.revoked_at.is_not(None))))
  throttles = await session.execute(
    sa.delete(LoginThrottle).where(
      LoginThrottle.last_failure_at < now - FORGET_AFTER, sa.or_(LoginThrottle.blocked_until.is_(None), LoginThrottle.blocked_until < now)
    )
  )
  states = await session.execute(sa.delete(OidcLoginState).where(OidcLoginState.expires_at < now))
  return {'sessions': _rowcount(sessions), 'login_throttle': _rowcount(throttles), 'oidc_login_state': _rowcount(states)}


async def prune_upstream_pages(session: AsyncSession, older_than_days: int) -> tuple[int, list[str]]:
  """Delete stored upstream pages not asked for in a while, unless pinned or with cached files.

  Args:
    session: The database session (the caller commits).
    older_than_days: Days since the last request (or fetch, if never requested).

  Returns:
    Number of pages deleted (their file rows go with them), and the storage keys of the core metadata and provenance
    documents cached for them, to delete once the transaction is committed.
  """
  cutoff = utcnow() - dt.timedelta(days=older_than_days)
  has_cached = sa.exists().where(UpstreamFile.project_id == UpstreamProject.id, UpstreamFile.cached_at.is_not(None)).correlate(UpstreamProject)
  unused = (UpstreamProject.pinned.is_(False), sa.func.coalesce(UpstreamProject.last_requested_at, UpstreamProject.fetched_at) < cutoff, ~has_cached)
  files = (
    await session.execute(
      sa.select(UpstreamFile.project_id, UpstreamFile.sha256, UpstreamFile.filename)
      .join(UpstreamProject, UpstreamFile.project_id == UpstreamProject.id)
      .where(*unused)
    )
  ).all()
  deleted = set(await session.scalars(sa.delete(UpstreamProject).where(*unused).returning(UpstreamProject.id).execution_options(synchronize_session=False)))
  return len(deleted), [key for project_id, sha256, filename in files if project_id in deleted for key in eviction.storage_keys(sha256, filename)]
