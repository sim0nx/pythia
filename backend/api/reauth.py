"""Confirming sensitive self-service changes with the current password."""

import fastapi
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api import state as app_state
from backend.api.problems import Problem
from backend.api.v1.schemas import Password, Strict
from backend.auth import passwords, throttle
from backend.auth.principal import Principal
from backend.db.models import AuthMethod, User, UserSession


class ReAuth(Strict):
  """Confirmation with the current password for sensitive changes (omit for OIDC-only accounts).

  Attributes:
    password: The current password.
  """

  password: Password | None = None


async def reauthenticate(request: fastapi.Request, session: AsyncSession, principal: Principal, user: User, password: str | None) -> None:
  """Check the current password, so a stolen session alone cannot change how the user signs in.

  Accounts without a password rely on their OIDC session instead. Attempts are throttled.

  Args:
    request: The current request.
    session: The database session.
    principal: The caller.
    user: The caller's account.
    password: The current password as given.

  Raises:
    Problem: 403 for a missing or wrong password, 429 while throttled.
  """
  if user.password_hash is None:
    user_session = await session.get(UserSession, principal.session_id) if principal.session_id is not None else None
    if user_session is not None and user_session.auth_method == AuthMethod.OIDC:
      return
    raise Problem(403, 'Re-authentication required')
  keys = [throttle.mfa_key(user.id)]
  wait = await throttle.reserve(app_state.database(request), keys, app_state.settings(request).login)  # counted first
  if wait is not None:
    raise Problem(429, 'Too many attempts', f'retry in {wait} seconds', retry_after=wait)
  if password is None or not await passwords.verify_password(user.password_hash, password):
    raise Problem(403, 'Re-authentication failed', 'the current password is wrong')
  await throttle.succeeded(session, keys)
