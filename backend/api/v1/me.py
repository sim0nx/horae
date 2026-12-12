"""Self-service for the logged-in user (`/me/*`): password, sessions, TOTP, recovery codes, security keys.

These endpoints also work for restricted sessions (forced password change, MFA enrollment).
"""

import datetime as dt
import uuid
from typing import Annotated, Any

import fastapi
import pydantic
import sqlalchemy as sa

from backend.api import state as app_state
from backend.api.problems import Problem
from backend.api.v1.schemas import Password, Strict
from backend.auth import mfa, passwords, sessions, throttle
from backend.auth.principal import AnyPrincipal, Principal, require_session
from backend.db.base import utcnow
from backend.db.engine import DbSession
from backend.db.models import AuthMethod, User, UserSession, WebAuthnCredential
from backend.services import users as user_service

# self-service changes need a browser session; an API key must not change passwords or second factors
router = fastapi.APIRouter(prefix='/me', tags=['me'], dependencies=[fastapi.Depends(require_session)])


class PasswordChange(Strict):
  """Change the own password.

  Attributes:
    current_password: The current password.
    new_password: The new password.
  """

  current_password: Password
  new_password: Password


class ReAuth(Strict):
  """Confirmation with the current password for sensitive changes (omit for OIDC-only accounts).

  Attributes:
    password: The current password.
  """

  password: Password | None = None


class TotpStart(pydantic.BaseModel):
  """Secret for the authenticator app (shown once).

  Attributes:
    secret: Base32 secret.
    otpauth_uri: URI for a QR code.
  """

  secret: str
  otpauth_uri: str


class TotpConfirm(Strict):
  """First code from the authenticator app.

  Attributes:
    code: The code.
  """

  code: Annotated[str, pydantic.StringConstraints(strip_whitespace=True, min_length=1, max_length=16)]


class RecoveryCodes(pydantic.BaseModel):
  """New recovery codes (shown once).

  Attributes:
    codes: The codes.
  """

  codes: list[str]


class TotpConfirmed(pydantic.BaseModel):
  """TOTP is active.

  Attributes:
    recovery_codes: Set when new codes were generated (shown once).
  """

  recovery_codes: list[str] | None


class SessionOut(pydantic.BaseModel):
  """One of the own sessions.

  Attributes:
    id: The session.
    current: The session of this request.
    auth_method: How it was established.
    created_at: Login time.
    last_seen_at: Last request.
    expires_at: Absolute end.
    ip: Client address at login.
    user_agent: Browser at login.
  """

  id: uuid.UUID
  current: bool
  auth_method: AuthMethod
  created_at: dt.datetime
  last_seen_at: dt.datetime
  expires_at: dt.datetime
  ip: str | None
  user_agent: str | None


class WebAuthnRegistration(Strict):
  """The `PublicKeyCredential` from navigator.credentials.create() and a label.

  Attributes:
    name: Label for the key.
    credential: The credential.
  """

  name: Annotated[str, pydantic.StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
  credential: dict[str, Any]


class WebAuthnOut(pydantic.BaseModel):
  """A registered security key.

  Attributes:
    id: The key's row id.
    name: Its label.
    created_at: When it was registered.
    last_used_at: Last successful use.
  """

  id: uuid.UUID
  name: str
  created_at: dt.datetime
  last_used_at: dt.datetime | None

  @classmethod
  def of(cls, row: WebAuthnCredential) -> 'WebAuthnOut':
    """Build from a model.

    Args:
      row: The credential.

    Returns:
      The API representation.
    """
    return cls(id=row.id, name=row.name, created_at=row.created_at, last_used_at=row.last_used_at)


async def _user(session: DbSession, principal: Principal) -> User:
  return await user_service.get_user(session, principal.id)


async def _own_session(session: DbSession, principal: Principal) -> UserSession | None:
  return await session.get(UserSession, principal.session_id) if principal.session_id is not None else None


async def _reauthenticate(request: fastapi.Request, session: DbSession, principal: Principal, user: User, password: str | None) -> None:
  # sensitive changes need the current password; OIDC-only accounts rely on their (fresh) OIDC session instead
  if user.password_hash is None:
    user_session = await _own_session(session, principal)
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


async def _ensure_factor_remains(session: DbSession, user: User, removing: mfa.MfaMethod) -> None:
  remaining = set(await mfa.methods(session, user)) - {removing, mfa.MfaMethod.RECOVERY}
  if await mfa.mfa_required(session, user) and not remaining:
    raise Problem(409, 'Conflict', 'a second factor is required; add another one before removing this')


@router.put('/password', status_code=204)
async def change_password(body: PasswordChange, request: fastapi.Request, response: fastapi.Response, session: DbSession, principal: AnyPrincipal) -> None:
  """Change the own password; ends all other sessions and renews the current one.

  Args:
    body: Current and new password.
    request: The current request.
    response: Receives the renewed session cookie.
    session: The database session.
    principal: The caller.

  Raises:
    Problem: 403 for a wrong current password, 422 if the new one is rejected.
  """
  user = await _user(session, principal)
  await _reauthenticate(request, session, principal, user, body.current_password)
  if await passwords.verify_password(user.password_hash, body.new_password):
    raise Problem(422, 'Password rejected', 'the new password must differ from the current one', problems=['must differ from the current password'])
  await user_service.change_own_password(session, user, body.new_password)
  await sessions.revoke_all(session, user.id, except_id=principal.session_id)
  user_session = await _own_session(session, principal)
  if user_session is not None:
    sessions.set_cookie(response, await sessions.rotate(session, user_session), app_state.settings(request).session)


@router.get('/sessions')
async def list_sessions(session: DbSession, principal: AnyPrincipal) -> list[SessionOut]:
  """Own active sessions.

  Args:
    session: The database session.
    principal: The caller.

  Returns:
    The sessions, oldest first.
  """
  now = utcnow()
  rows = await session.scalars(
    sa.select(UserSession)
    .where(UserSession.user_id == principal.id, UserSession.revoked_at.is_(None), UserSession.expires_at > now)
    .order_by(UserSession.created_at, UserSession.id)
  )
  return [
    SessionOut(
      id=row.id,
      current=row.id == principal.session_id,
      auth_method=row.auth_method,
      created_at=row.created_at,
      last_seen_at=row.last_seen_at,
      expires_at=row.expires_at,
      ip=row.ip,
      user_agent=row.user_agent,
    )
    for row in rows
  ]


@router.delete('/sessions/{session_id}', status_code=204)
async def revoke_session(session_id: uuid.UUID, session: DbSession, principal: AnyPrincipal) -> None:
  """End one of the own sessions (e.g. a forgotten browser).

  Args:
    session_id: The session.
    session: The database session.
    principal: The caller.

  Raises:
    Problem: 404 if it is not one of the own sessions.
  """
  row = await session.get(UserSession, session_id)
  if row is None or row.user_id != principal.id:
    raise Problem(404, 'Session not found')
  sessions.revoke(row)


@router.post('/totp')
async def start_totp(body: ReAuth, request: fastapi.Request, session: DbSession, principal: AnyPrincipal) -> TotpStart:
  """Begin TOTP setup (needs the current password, so a stolen session cannot add its own factor); confirm with a first code.

  Args:
    body: The current password.
    request: The current request.
    session: The database session.
    principal: The caller.

  Returns:
    The secret (shown once).
  """
  user = await _user(session, principal)
  await _reauthenticate(request, session, principal, user, body.password)
  secret, uri = await mfa.start_totp(session, app_state.secretbox(request), user)
  return TotpStart(secret=secret, otpauth_uri=uri)


@router.post('/totp/confirm')
async def confirm_totp(body: TotpConfirm, request: fastapi.Request, session: DbSession, principal: AnyPrincipal) -> TotpConfirmed:
  """Activate TOTP; the first time, recovery codes are generated and returned once.

  Args:
    body: The first code.
    request: The current request.
    session: The database session.
    principal: The caller.

  Returns:
    New recovery codes, if any.
  """
  return TotpConfirmed(recovery_codes=await mfa.confirm_totp(session, app_state.secretbox(request), await _user(session, principal), body.code))


@router.delete('/totp', status_code=204)
async def remove_totp(body: ReAuth, request: fastapi.Request, session: DbSession, principal: AnyPrincipal) -> None:
  """Remove TOTP (needs the current password).

  Args:
    body: The current password.
    request: The current request.
    session: The database session.
    principal: The caller.
  """
  user = await _user(session, principal)
  await _reauthenticate(request, session, principal, user, body.password)
  await _ensure_factor_remains(session, user, mfa.MfaMethod.TOTP)
  await mfa.remove_totp(session, user)


@router.post('/recovery-codes')
async def regenerate_recovery_codes(body: ReAuth, request: fastapi.Request, session: DbSession, principal: AnyPrincipal) -> RecoveryCodes:
  """Replace all recovery codes (needs the current password).

  Args:
    body: The current password.
    request: The current request.
    session: The database session.
    principal: The caller.

  Returns:
    The new codes (shown once).
  """
  user = await _user(session, principal)
  await _reauthenticate(request, session, principal, user, body.password)
  return RecoveryCodes(codes=await mfa.regenerate_recovery_codes(session, user))


@router.post('/webauthn/register/options')
async def webauthn_register_options(body: ReAuth, request: fastapi.Request, session: DbSession, principal: AnyPrincipal) -> dict[str, Any]:
  """Options for navigator.credentials.create() (needs the current password, like every change of second factors).

  Args:
    body: The current password.
    request: The current request.
    session: The database session.
    principal: The caller.

  Returns:
    The WebAuthn creation options.

  Raises:
    Problem: 400 without a browser session.
  """
  user_session = await _own_session(session, principal)
  if user_session is None:
    raise Problem(400, 'A browser session is required')
  user = await _user(session, principal)
  await _reauthenticate(request, session, principal, user, body.password)
  challenge, options = await mfa.registration_options(session, app_state.settings(request).webauthn, user)
  user_session.webauthn_challenge = challenge
  return options


@router.post('/webauthn/register/verify', status_code=201)
async def webauthn_register_verify(body: WebAuthnRegistration, request: fastapi.Request, session: DbSession, principal: AnyPrincipal) -> WebAuthnOut:
  """Store a new security key after verifying the authenticator's response.

  Args:
    body: The credential and a label.
    request: The current request.
    session: The database session.
    principal: The caller.

  Returns:
    The registered key.

  Raises:
    Problem: 400 without a browser session.
  """
  user_session = await _own_session(session, principal)
  if user_session is None:
    raise Problem(400, 'A browser session is required')
  challenge, user_session.webauthn_challenge = user_session.webauthn_challenge, None
  user = await _user(session, principal)
  row = await mfa.register(session, app_state.settings(request).webauthn, user, challenge=challenge, credential=body.credential, name=body.name)
  return WebAuthnOut.of(row)


@router.get('/webauthn')
async def list_webauthn(session: DbSession, principal: AnyPrincipal) -> list[WebAuthnOut]:
  """Own security keys.

  Args:
    session: The database session.
    principal: The caller.

  Returns:
    The keys, oldest first.
  """
  rows = await session.scalars(
    sa.select(WebAuthnCredential).where(WebAuthnCredential.user_id == principal.id).order_by(WebAuthnCredential.created_at, WebAuthnCredential.id)
  )
  return [WebAuthnOut.of(row) for row in rows]


@router.delete('/webauthn/{credential_id}', status_code=204)
async def remove_webauthn(credential_id: uuid.UUID, body: ReAuth, request: fastapi.Request, session: DbSession, principal: AnyPrincipal) -> None:
  """Remove a security key (needs the current password).

  Args:
    credential_id: The key's row id.
    body: The current password.
    request: The current request.
    session: The database session.
    principal: The caller.
  """
  user = await _user(session, principal)
  await _reauthenticate(request, session, principal, user, body.password)
  others = await session.scalar(
    sa.select(sa.func.count()).select_from(WebAuthnCredential).where(WebAuthnCredential.user_id == user.id, WebAuthnCredential.id != credential_id)
  )
  if others == 0:
    await _ensure_factor_remains(session, user, mfa.MfaMethod.WEBAUTHN)
  await mfa.remove_webauthn(session, user, credential_id)
