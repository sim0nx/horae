"""Authentication of the DAV tree: app passwords (API keys) and, if allowed, the account password.

There is no access without an account: no public calendars, no secret links.

Cookies are never looked at: a browser session must not authenticate DAV requests (CSRF).
"""

import base64
import binascii
import dataclasses
import hashlib
import hmac
import secrets
import time

import fastapi
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api import state as app_state
from backend.api.problems import Problem
from backend.auth import api_keys, mfa, passwords, sessions, throttle
from backend.auth.permissions import GlobalPermission
from backend.auth.principal import AuthVia, Principal, PrincipalKind, authenticate_api_key, credential_token
from backend.dav.context import unauthorized
from backend.dav.errors import DavError
from backend.db.models import DavPrincipal, User, UserStatus
from backend.services import access, principals
from backend.services import users as user_service
from backend.services.access import Caller

# DAV clients send the password with every request; argon2 (deliberately slow) runs once per password and interval
_CACHE_SECONDS = 300
_CACHE_SIZE = 10_000
_CACHE_KEY = secrets.token_bytes(32)


@dataclasses.dataclass(frozen=True, slots=True)
class Login:
  """Who a DAV request comes from.

  Attributes:
    caller: For access decisions.
    principal: The account, for the audit log.
  """

  caller: Caller
  principal: Principal


class _VerifiedPasswords:
  # maps a keyed digest of (password hash, password) to its expiry; a changed password changes the key
  def __init__(self) -> None:
    self._entries: dict[bytes, float] = {}

  @staticmethod
  def key(password_hash: str, password: str) -> bytes:
    return hmac.digest(_CACHE_KEY, f'{password_hash}\0{password}'.encode(), hashlib.sha256)

  def holds(self, key: bytes) -> bool:
    return self._entries.get(key, 0) > time.monotonic()

  def add(self, key: bytes) -> None:
    now = time.monotonic()
    if len(self._entries) >= _CACHE_SIZE:
      self._entries = {item: expires for item, expires in self._entries.items() if expires > now}
      if len(self._entries) >= _CACHE_SIZE:
        self._entries.clear()
    self._entries[key] = now + _CACHE_SECONDS


_verified = _VerifiedPasswords()


def _basic(request: fastapi.Request) -> tuple[str, str] | None:
  scheme, _, value = request.headers.get('authorization', '').partition(' ')
  if scheme.lower() != 'basic':
    return None
  try:
    username, colon, password = base64.b64decode(value.strip(), validate=True).decode().partition(':')
  except (binascii.Error, UnicodeDecodeError):
    return None
  return (username, password) if colon else None


async def _account_password(request: fastapi.Request, session: AsyncSession, username: str, password: str) -> Principal:
  settings, database = app_state.settings(request), app_state.database(request)
  user: User | None = await user_service.find_user_by_email(session, username)
  stored = user.password_hash if user is not None else None
  key = _verified.key(stored, password) if stored is not None else b''
  if not _verified.holds(key):
    keys = [throttle.account_key(username), throttle.ip_key(sessions.client_ip(request))]
    wait = await throttle.reserve(database, keys, settings.login)
    if wait is not None:
      raise Problem(429, 'Too many attempts', f'retry in {wait} seconds', retry_after=wait)
    if not await passwords.verify_password(stored, password):
      raise Problem(401, 'Invalid credentials')
    await throttle.succeeded(session, keys)
    _verified.add(key)
  if user is None or user.status != UserStatus.ACTIVE or not user.allow_password or user.must_change_password:
    raise Problem(401, 'Invalid credentials')
  if await mfa.mfa_required(session, user) or await mfa.has_second_factor(session, user):
    # Basic has no place for a second factor, so the password alone must not be enough
    raise Problem(401, 'Invalid credentials', 'this account needs an app password')
  return Principal.for_user(user.id, user.email, user.global_permissions, via=AuthVia.PASSWORD)


async def _dav_principal(session: AsyncSession, principal: Principal) -> DavPrincipal | None:
  if principal.kind == PrincipalKind.USER:
    return await principals.of_user(session, principal.id)
  return await principals.of_service_account(session, principal.id)


async def caller_of(session: AsyncSession, principal: Principal, *, admin_content_access: bool) -> Caller:
  """The DAV caller of an authenticated account (also used by the web API).

  Args:
    session: The database session.
    principal: The account.
    admin_content_access: Setting `dav.admin_content_access`.

  Returns:
    The caller.

  Raises:
    DavError: 403 if the account has no DAV principal.
  """
  row = await _dav_principal(session, principal)
  if row is None:
    raise DavError(403, 'this account has no calendars')
  content_admin = admin_content_access and principal.has(GlobalPermission.ADMIN)
  return await access.caller_for(session, row, read_only=principal.read_only, content_admin=content_admin)


async def authenticate(request: fastapi.Request, session: AsyncSession) -> Login:
  """Find out who sends a DAV request.

  Args:
    request: The request.
    session: Its database session (nothing written yet: throttling uses its own transactions).

  Returns:
    The login.

  Raises:
    DavError: 401 for missing or wrong credentials, 403 for restricted accounts.
  """
  settings = app_state.settings(request)
  token = credential_token(request)
  if token is None:
    raise unauthorized(settings.dav.realm)
  basic = _basic(request)
  try:
    if basic is not None and api_keys.parse(token) is None and settings.dav.allow_account_password:
      principal = await _account_password(request, session, *basic)
    else:
      principal = await authenticate_api_key(request, session, token)
  except Problem as exc:
    if exc.status == 401:
      raise unauthorized(settings.dav.realm, exc.detail or exc.title) from exc
    raise
  if principal.restriction is not None:
    raise DavError(403, 'sign in to the web interface first: this account has a pending action')
  return Login(await caller_of(session, principal, admin_content_access=settings.dav.admin_content_access), principal)
