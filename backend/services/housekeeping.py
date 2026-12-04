"""`pythia prune`: expired authentication state and upstream pages nobody asks for any more."""

import datetime as dt

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.throttle import FORGET_AFTER
from backend.db.base import utcnow
from backend.db.models import LoginThrottle, OidcLoginState, UpstreamFile, UpstreamProject, UserSession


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


async def prune_upstream_pages(session: AsyncSession, older_than_days: int) -> int:
  """Delete stored upstream pages not asked for in a while, unless pinned or with cached files.

  Args:
    session: The database session (the caller commits).
    older_than_days: Days since the last request (or fetch, if never requested).

  Returns:
    Number of pages deleted (their file rows go with them).
  """
  cutoff = utcnow() - dt.timedelta(days=older_than_days)
  has_cached = sa.exists().where(UpstreamFile.project_id == UpstreamProject.id, UpstreamFile.cached_at.is_not(None))
  result = await session.execute(
    sa.delete(UpstreamProject).where(
      UpstreamProject.pinned.is_(False),
      sa.func.coalesce(UpstreamProject.last_requested_at, UpstreamProject.fetched_at) < cutoff,
      ~has_cached,
    )
  )
  return _rowcount(result)
