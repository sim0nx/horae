"""`horae prune`: expired authentication state, locks and old sync history."""

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.throttle import FORGET_AFTER
from backend.db.base import utcnow
from backend.db.models import Lock, LoginThrottle, OidcLoginState, UserSession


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


async def prune_dav_state(session: AsyncSession) -> dict[str, int]:
  """Delete expired WebDAV locks.

  Args:
    session: The database session (the caller commits).

  Returns:
    Deleted rows per table.
  """
  now = utcnow()
  locks = await session.execute(sa.delete(Lock).where(Lock.expires_at < now))
  return {'dav_lock': _rowcount(locks)}
