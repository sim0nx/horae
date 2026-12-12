"""Server-side browser sessions: random token in a cookie, SHA-256 of it in the database."""

import datetime as dt
import hashlib
import secrets
import uuid

import fastapi
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.base import utcnow
from backend.db.models import AuthMethod, SessionState, User, UserSession
from backend.settings import SessionSettings

TOKEN_BYTES = 32
# last_seen columns are written at most this often per session (avoids a DB write on every request)
TOUCH_INTERVAL = dt.timedelta(seconds=60)
SAFE_METHODS = frozenset({'GET', 'HEAD', 'OPTIONS'})
CSRF_HEADER = 'X-CSRF-Token'
MAX_TOKEN_LENGTH = 128


def cookie_name(settings: SessionSettings) -> str:
  """The session cookie's name: `__Host-` prefix (Secure, Path=/, no Domain) whenever the cookie is Secure.

  Args:
    settings: Session settings.

  Returns:
    The cookie name.
  """
  return '__Host-horae_session' if settings.cookie_secure else 'horae_session'


def hash_token(token: str) -> str:
  """Lookup key of a session token.

  Args:
    token: The cookie token.

  Returns:
    Its SHA-256 (hex).
  """
  return hashlib.sha256(token.encode()).hexdigest()


def client_ip(request: fastapi.Request) -> str | None:
  """Client address (already resolved from trusted proxy headers by the proxy middleware).

  Args:
    request: The current request.

  Returns:
    The address, if known.
  """
  return request.client.host if request.client else None


async def create(
  session: AsyncSession, user: User, *, state: SessionState, method: AuthMethod, request: fastapi.Request, settings: SessionSettings
) -> tuple[str, UserSession]:
  """Start a session.

  Args:
    session: The database session.
    user: The user logging in.
    state: Active, or waiting for the second factor.
    method: Password or OIDC.
    request: The login request (client address and user agent are recorded).
    settings: Session settings.

  Returns:
    The cookie token (shown once) and the session row.
  """
  token = secrets.token_urlsafe(TOKEN_BYTES)
  now = utcnow()
  lifetime = dt.timedelta(minutes=settings.mfa_timeout_minutes) if state == SessionState.MFA_PENDING else dt.timedelta(hours=settings.absolute_timeout_hours)
  user_session = UserSession(
    token_hash=hash_token(token),
    user_id=user.id,
    state=state,
    auth_method=method,
    csrf_token=secrets.token_urlsafe(TOKEN_BYTES),
    created_at=now,
    last_seen_at=now,
    expires_at=now + lifetime,
    ip=client_ip(request),
    user_agent=(request.headers.get('user-agent') or '')[:300] or None,
  )
  session.add(user_session)
  await session.flush()
  return token, user_session


async def activate(session: AsyncSession, user_session: UserSession, settings: SessionSettings) -> str:
  """Finish the second factor: rotate the token and CSRF token (no fixation) and start the full lifetime.

  Args:
    session: The database session.
    user_session: The pending session.
    settings: Session settings.

  Returns:
    The new cookie token.
  """
  token = secrets.token_urlsafe(TOKEN_BYTES)
  now = utcnow()
  user_session.token_hash = hash_token(token)
  user_session.csrf_token = secrets.token_urlsafe(TOKEN_BYTES)
  user_session.state = SessionState.ACTIVE
  user_session.webauthn_challenge = None
  user_session.last_seen_at = now
  user_session.expires_at = now + dt.timedelta(hours=settings.absolute_timeout_hours)
  await session.flush()
  return token


async def rotate(session: AsyncSession, user_session: UserSession) -> str:
  """New token for an existing session (after a password change or privilege change).

  Args:
    session: The database session.
    user_session: The session.

  Returns:
    The new cookie token.
  """
  token = secrets.token_urlsafe(TOKEN_BYTES)
  user_session.token_hash = hash_token(token)
  await session.flush()
  return token


async def lookup(session: AsyncSession, token: str | None, settings: SessionSettings, *, state: SessionState) -> UserSession | None:
  """The valid session for a cookie token in the given state.

  Args:
    session: The database session.
    token: The cookie token.
    settings: Session settings.
    state: The state the session must be in.

  Returns:
    The session, or None (unknown, expired, idle, revoked, wrong state).
  """
  if token is None or not 0 < len(token) <= MAX_TOKEN_LENGTH:
    return None
  user_session = await session.scalar(sa.select(UserSession).where(UserSession.token_hash == hash_token(token)))
  if user_session is None or user_session.revoked_at is not None or user_session.state != state:
    return None
  now = utcnow()
  if now >= user_session.expires_at:
    return None
  if state == SessionState.ACTIVE and now - user_session.last_seen_at > dt.timedelta(minutes=settings.idle_timeout_minutes):
    return None
  return user_session


def touch(user_session: UserSession, user: User) -> None:
  """Update last-seen timestamps (throttled).

  Args:
    user_session: The session.
    user: Its user.
  """
  now = utcnow()
  if now - user_session.last_seen_at >= TOUCH_INTERVAL:
    user_session.last_seen_at = now
  if user.last_seen_at is None or now - user.last_seen_at >= TOUCH_INTERVAL:
    user.last_seen_at = now


def revoke(user_session: UserSession) -> None:
  """End a session.

  Args:
    user_session: The session.
  """
  user_session.revoked_at = utcnow()


async def revoke_all(session: AsyncSession, user_id: uuid.UUID, *, except_id: uuid.UUID | None = None) -> None:
  """End all sessions of a user (e.g. after a password change or when the user is blocked).

  Args:
    session: The database session.
    user_id: The user.
    except_id: A session to keep (the caller's own).
  """
  query = sa.update(UserSession).where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None)).values(revoked_at=utcnow())
  if except_id is not None:
    query = query.where(UserSession.id != except_id)
  await session.execute(query)


def set_cookie(response: fastapi.Response, token: str, settings: SessionSettings) -> None:
  """Set the session cookie: HttpOnly, SameSite=Strict, Path=/, Secure unless disabled for development.

  Args:
    response: The response.
    token: The cookie token.
    settings: Session settings.
  """
  response.set_cookie(
    cookie_name(settings),
    token,
    max_age=settings.absolute_timeout_hours * 3600,
    path='/',
    secure=settings.cookie_secure,
    httponly=True,
    samesite='strict',
  )


def clear_cookie(response: fastapi.Response, settings: SessionSettings) -> None:
  """Remove the session cookie.

  Args:
    response: The response.
    settings: Session settings.
  """
  response.delete_cookie(cookie_name(settings), path='/', secure=settings.cookie_secure, httponly=True, samesite='strict')
