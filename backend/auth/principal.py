"""The authenticated caller of a request and permission checks.

API keys come in `Authorization: Bearer <key>` or as the password of HTTP Basic (any username). The DAV tree has its own
authentication (`backend.dav.auth`) on top of the same API keys.
"""

import base64
import binascii
import enum
import hmac
import urllib.parse
import uuid
from collections.abc import Awaitable, Callable
from typing import Annotated

import fastapi
import pydantic
import sqlalchemy as sa

from backend.api import state as app_state
from backend.api.problems import Problem
from backend.auth import api_keys, mfa, sessions, throttle
from backend.auth.permissions import GlobalPermission, expand
from backend.db.base import utcnow
from backend.db.engine import DbSession
from backend.db.models import ApiKey, AuthMethod, ServiceAccount, ServiceAccountStatus, SessionState, User, UserStatus
from backend.settings import Settings


class PrincipalKind(enum.StrEnum):
  """Who is calling.

  Attributes:
    USER: A person.
    SERVICE_ACCOUNT: Automation acting through an API key.
    SYSTEM: CLI commands and maintenance jobs.
  """

  USER = 'user'
  SERVICE_ACCOUNT = 'service_account'
  SYSTEM = 'system'


class AuthVia(enum.StrEnum):
  """How the request authenticated.

  Attributes:
    SESSION: Browser session cookie.
    API_KEY: API key (Bearer or Basic).
    PASSWORD: Account password over HTTP Basic (only the DAV tree, if allowed).
  """

  SESSION = 'session'
  API_KEY = 'api_key'
  PASSWORD = 'password'  # noqa: S105  # the name of a login method


class Restriction(enum.StrEnum):
  """Why a logged-in user may only use self-service endpoints for now.

  Attributes:
    PASSWORD_CHANGE: The admin set a one-time password; the user must choose a new one.
    MFA_ENROLLMENT: A second factor is required but not set up yet.
  """

  PASSWORD_CHANGE = 'password_change'  # noqa: S105
  MFA_ENROLLMENT = 'mfa_enrollment'


class Principal(pydantic.BaseModel):
  """An authenticated caller; `permissions` are already expanded (`admin` implies all).

  Attributes:
    model_config: Immutable, no unknown fields.
    kind: User, service account or system.
    id: The user's or service account's id.
    label: E-mail or name (for the audit log).
    permissions: Effective global permissions.
    via: Session or API key.
    session_id: The browser session, if any.
    api_key_id: The API key, if any.
    restriction: Set while only self-service endpoints may be used.
    read_only: An API key that can only read.
  """

  model_config = pydantic.ConfigDict(frozen=True, extra='forbid')

  kind: PrincipalKind
  id: uuid.UUID
  label: str
  permissions: frozenset[GlobalPermission]
  via: AuthVia = AuthVia.SESSION
  session_id: uuid.UUID | None = None
  api_key_id: uuid.UUID | None = None
  restriction: Restriction | None = None
  read_only: bool = False

  @classmethod
  def for_user(
    cls,
    user_id: uuid.UUID,
    label: str,
    permissions: frozenset[GlobalPermission],
    *,
    session_id: uuid.UUID | None = None,
    restriction: Restriction | None = None,
    via: AuthVia | None = None,
    api_key_id: uuid.UUID | None = None,
  ) -> 'Principal':
    """Principal of a user (browser session or API key).

    Args:
      user_id: The user.
      label: The user's e-mail.
      permissions: Global permissions as granted (expanded here).
      session_id: The browser session, if any.
      restriction: Self-service restriction, if any.
      via: Session (default) or API key.
      api_key_id: The API key, if any.

    Returns:
      The principal.
    """
    return cls(
      kind=PrincipalKind.USER,
      id=user_id,
      label=label,
      permissions=expand(permissions),
      session_id=session_id,
      restriction=restriction,
      via=via or AuthVia.SESSION,
      api_key_id=api_key_id,
    )

  def has(self, *permissions: GlobalPermission) -> bool:
    """Whether the principal holds every given permission.

    Args:
      *permissions: The permissions to check.

    Returns:
      True if all are held.
    """
    return all(permission in self.permissions for permission in permissions)


def system_principal(label: str = 'system') -> Principal:
  """Principal for CLI commands and maintenance jobs (all permissions, no user behind it).

  Args:
    label: Name for the audit log.

  Returns:
    The principal.
  """
  return Principal(kind=PrincipalKind.SYSTEM, id=uuid.UUID(int=0), label=label, permissions=expand({GlobalPermission.ADMIN}))


def _origin_of(url: str) -> str:
  parts = urllib.parse.urlsplit(url)
  return f'{parts.scheme}://{parts.netloc}'


def allowed_origins(request: fastapi.Request, settings: Settings) -> frozenset[str]:
  """Origins browsers may send state-changing requests from.

  `server.allowed_origins` if set, else the origin of `server.public_url`, else the request's own origin (same-origin only).

  Args:
    request: The current request.
    settings: Application settings.

  Returns:
    The allowed origins.
  """
  if settings.server.allowed_origins:
    return frozenset(settings.server.allowed_origins)
  if settings.server.public_url is not None:
    return frozenset({_origin_of(settings.server.public_url)})
  return frozenset({f'{request.url.scheme}://{request.headers.get("host", "")}'})


def _check_origin(request: fastapi.Request, settings: Settings) -> None:
  # browsers always send Origin on cross-site and state-changing requests; scripts and DAV clients don't, and need no check
  origin = request.headers.get('origin')
  if origin is not None and origin not in allowed_origins(request, settings):
    raise Problem(403, 'Origin not allowed')


def check_origin(request: fastapi.Request) -> None:
  """Dependency for unauthenticated state-changing endpoints (login): refuse foreign origins.

  Args:
    request: The current request.
  """
  _check_origin(request, app_state.settings(request))


def credential_token(request: fastapi.Request) -> str | None:
  """API key from `Authorization: Bearer <key>` or HTTP Basic with the key as password.

  Args:
    request: The current request.

  Returns:
    The token, '' for a malformed or unsupported Authorization header, None if there is none.
  """
  header = request.headers.get('authorization')
  if header is None:
    return None
  scheme, _, value = header.partition(' ')
  if scheme.lower() == 'bearer':
    return value.strip()
  if scheme.lower() == 'basic':
    try:
      decoded = base64.b64decode(value.strip(), validate=True).decode()
    except (binascii.Error, UnicodeDecodeError):
      return ''
    return decoded.partition(':')[2]
  return ''


async def authenticate_api_key(request: fastapi.Request, session: DbSession, token: str) -> Principal:
  """Resolve an API key.

  Args:
    request: The current request.
    session: The request's database session.
    token: The key.

  Returns:
    The principal of the key's owner.

  Raises:
    Problem: 401 for an invalid key, 429 for an invalid key while the address is throttled.
  """
  settings = app_state.settings(request)
  database = app_state.database(request)
  ip_key = throttle.key_ip_key(sessions.client_ip(request))

  parsed = api_keys.parse(token)
  key = await session.scalar(sa.select(ApiKey).where(ApiKey.key_id == parsed[0])) if parsed is not None else None
  valid = parsed is not None and api_keys.secret_matches(parsed[1], key.secret_hash if key is not None else None)
  now = utcnow()
  if not valid or key is None or key.revoked_at is not None or (key.expires_at is not None and key.expires_at <= now):
    # only a wrong key counts against the address and only a wrong key waits: one device with an old key
    # must not lock out the valid keys behind the same address
    wait = await throttle.retry_after(database, [ip_key])
    if wait is not None:
      raise Problem(429, 'Too many attempts', f'retry in {wait} seconds', retry_after=wait)
    await throttle.record_failure(database, [ip_key], settings.login)
    raise Problem(401, 'Invalid API key')

  restriction = None
  if key.owner_user_id is not None:
    user = await session.get(User, key.owner_user_id)
    if user is None or user.status != UserStatus.ACTIVE:
      raise Problem(401, 'Invalid API key')
    owner_permissions = expand(user.global_permissions)
    if user.must_change_password:
      restriction = Restriction.PASSWORD_CHANGE
    if user.last_seen_at is None or now - user.last_seen_at >= sessions.TOUCH_INTERVAL:
      user.last_seen_at = now
    kind, owner_id, label = PrincipalKind.USER, user.id, user.email
  else:
    account = await session.get(ServiceAccount, key.owner_service_account_id)
    if account is None or account.status != ServiceAccountStatus.ACTIVE:
      raise Problem(401, 'Invalid API key')
    owner_permissions = expand(account.global_permissions)
    if account.last_seen_at is None or now - account.last_seen_at >= sessions.TOUCH_INTERVAL:
      account.last_seen_at = now
    kind, owner_id, label = PrincipalKind.SERVICE_ACCOUNT, account.id, account.name

  # a key never has more than its owner holds now; an optional allow-list narrows it further
  if key.permissions is not None:
    owner_permissions &= expand({GlobalPermission(value) for value in key.permissions})
    if GlobalPermission.ADMIN not in key.permissions:
      owner_permissions -= {GlobalPermission.ADMIN}
  if key.last_used_at is None or now - key.last_used_at >= sessions.TOUCH_INTERVAL:
    key.last_used_at = now
    key.last_used_ip = sessions.client_ip(request)

  return Principal(
    kind=kind,
    id=owner_id,
    label=label,
    permissions=owner_permissions,
    via=AuthVia.API_KEY,
    api_key_id=key.id,
    restriction=restriction,
    read_only=key.read_only,
  )


async def authenticate(request: fastapi.Request, session: DbSession) -> Principal:
  """Resolve the caller: an API key in the Authorization header, else the session cookie.

  Cookie-authenticated unsafe requests also need the CSRF header (browsers never send API keys on their own,
  so key requests need no CSRF protection).

  Args:
    request: The current request.
    session: The request's database session.

  Returns:
    The principal (cached on the request).

  Raises:
    Problem: 401 if not authenticated, 403 on a CSRF or origin failure, 429 while throttled.
  """
  cached = getattr(request.state, 'principal', None)
  if isinstance(cached, Principal):
    return cached

  token = credential_token(request)
  if token is not None:
    principal = await authenticate_api_key(request, session, token)
    if principal.read_only and request.method not in sessions.SAFE_METHODS:
      raise Problem(403, 'Permission denied', 'this API key can only read')
    request.state.principal = principal
    return principal

  settings = app_state.settings(request)
  cookie = request.cookies.get(sessions.cookie_name(settings.session))
  user_session = await sessions.lookup(session, cookie, settings.session, state=SessionState.ACTIVE)
  if user_session is None:
    raise Problem(401, 'Authentication required')
  user = await session.get(User, user_session.user_id)
  if user is None or user.status != UserStatus.ACTIVE:
    # blocking a user revokes their sessions; this check covers any session that slipped through
    raise Problem(401, 'Authentication required')

  if request.method not in sessions.SAFE_METHODS:
    _check_origin(request, settings)
    header = request.headers.get(sessions.CSRF_HEADER, '')
    if not hmac.compare_digest(header.encode(), user_session.csrf_token.encode()):
      raise Problem(403, 'CSRF token missing or invalid')

  sessions.touch(user_session, user)

  restriction = None
  if user.must_change_password and user_session.auth_method == AuthMethod.PASSWORD:
    restriction = Restriction.PASSWORD_CHANGE
  elif user_session.auth_method == AuthMethod.PASSWORD and await mfa.mfa_required(session, user) and not await mfa.has_second_factor(session, user):
    restriction = Restriction.MFA_ENROLLMENT

  principal = Principal.for_user(user.id, user.email, user.global_permissions, session_id=user_session.id, restriction=restriction)
  request.state.principal = principal
  return principal


AnyPrincipal = Annotated[Principal, fastapi.Depends(authenticate)]


def get_principal(principal: AnyPrincipal) -> Principal:
  """The authenticated, unrestricted principal (restricted sessions may only use self-service endpoints).

  Args:
    principal: The authenticated principal.

  Returns:
    The principal.

  Raises:
    Problem: 403 if the session is restricted.
  """
  if principal.restriction is not None:
    raise Problem(403, 'Action required', principal.restriction.value, restriction=principal.restriction.value)
  return principal


CurrentPrincipal = Annotated[Principal, fastapi.Depends(get_principal)]


def require_session(principal: AnyPrincipal) -> Principal:
  """Only browser sessions (not API keys) may manage credentials and self-service settings.

  Args:
    principal: The authenticated principal.

  Returns:
    The principal.

  Raises:
    Problem: 403 for API-key requests.
  """
  if principal.via != AuthVia.SESSION:
    raise Problem(403, 'Not allowed with an API key', 'sign in with a browser session for this action')
  return principal


SessionPrincipal = Annotated[Principal, fastapi.Depends(require_session)]


def require(*permissions: GlobalPermission) -> Callable[[Principal], Awaitable[Principal]]:
  """Dependency factory: the principal must hold every given permission.

  Args:
    *permissions: The required permissions.

  Returns:
    The dependency (403 if a permission is missing).
  """

  async def dependency(principal: CurrentPrincipal) -> Principal:
    if not principal.has(*permissions):
      raise Problem(403, 'Permission denied', f'requires: {", ".join(sorted(permissions))}')
    return principal

  return dependency
