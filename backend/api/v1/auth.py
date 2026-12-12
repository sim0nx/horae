"""Login (password + second factor), logout and the current user (`/auth/*`)."""

import enum
import hmac
from typing import Annotated, Any

import fastapi
import pydantic

from backend.api import state as app_state
from backend.api.problems import Problem
from backend.auth import mfa, passwords, sessions, throttle
from backend.auth.permissions import GlobalPermission
from backend.auth.principal import AnyPrincipal, Restriction, check_origin
from backend.db.engine import DbSession
from backend.db.models import AuthMethod, SessionState, User, UserSession, UserStatus
from backend.services import users as user_service

router = fastapi.APIRouter(prefix='/auth', tags=['auth'])

INVALID_CREDENTIALS = 'Invalid credentials'


class LoginStatus(enum.StrEnum):
  """Outcome of a successful login step.

  Attributes:
    OK: Logged in.
    MFA_REQUIRED: The second factor is outstanding.
  """

  OK = 'ok'
  MFA_REQUIRED = 'mfa_required'


class LoginRequest(pydantic.BaseModel):
  """E-mail and password.

  Attributes:
    model_config: Unknown fields are an error.
    email: Login name.
    password: Password.
  """

  model_config = pydantic.ConfigDict(extra='forbid')

  email: Annotated[str, pydantic.StringConstraints(strip_whitespace=True, min_length=1, max_length=320)]
  password: Annotated[str, pydantic.StringConstraints(min_length=1, max_length=1024)]


class LoginResult(pydantic.BaseModel):
  """Result of a login step; the session cookie is set on the response.

  Attributes:
    status: Logged in, or second factor outstanding.
    csrf_token: Token to send in the CSRF header.
    mfa_methods: Available second factors (when outstanding).
    restriction: Pending action that limits the session to self-service.
  """

  status: LoginStatus
  csrf_token: str
  mfa_methods: list[mfa.MfaMethod] = []
  restriction: Restriction | None = None


class CodeRequest(pydantic.BaseModel):
  """A TOTP or recovery code.

  Attributes:
    model_config: Unknown fields are an error.
    code: The code.
  """

  model_config = pydantic.ConfigDict(extra='forbid')

  code: Annotated[str, pydantic.StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]


class WebAuthnAssertion(pydantic.BaseModel):
  """The `PublicKeyCredential` returned by navigator.credentials.get(), JSON-encoded.

  Attributes:
    model_config: Unknown fields are an error.
    credential: The credential.
  """

  model_config = pydantic.ConfigDict(extra='forbid')

  credential: dict[str, Any]


class Me(pydantic.BaseModel):
  """The logged-in user.

  Attributes:
    id: The user.
    email: E-mail address.
    full_name: Display name.
    permissions: Effective global permissions.
    csrf_token: Token to send in the CSRF header.
    restriction: Pending action that limits the session to self-service.
    auth_method: How the session was established.
    mfa_required: Password logins need a second factor.
    mfa_methods: Second factors set up.
  """

  id: str
  email: str
  full_name: str
  permissions: list[GlobalPermission]
  csrf_token: str
  restriction: Restriction | None
  auth_method: AuthMethod
  mfa_required: bool
  mfa_methods: list[mfa.MfaMethod]


async def _restriction(session: DbSession, user: User) -> Restriction | None:
  if user.must_change_password:
    return Restriction.PASSWORD_CHANGE
  if await mfa.mfa_required(session, user) and not await mfa.has_second_factor(session, user):
    return Restriction.MFA_ENROLLMENT
  return None


@router.post('/login', dependencies=[fastapi.Depends(check_origin)])
async def login(body: LoginRequest, request: fastapi.Request, response: fastapi.Response, session: DbSession) -> LoginResult:
  """Password step. Unknown users, wrong passwords and blocked accounts get the same answer (no enumeration).

  Args:
    body: E-mail and password.
    request: The current request.
    response: Receives the session cookie.
    session: The database session.

  Returns:
    Logged in, or the second factor is outstanding.

  Raises:
    Problem: 401 for invalid credentials, 429 while throttled.
  """
  settings, database = app_state.settings(request), app_state.database(request)
  request.state.audit_actor_label = body.email.lower()
  keys = [throttle.account_key(body.email), throttle.ip_key(sessions.client_ip(request))]
  wait = await throttle.reserve(database, keys, settings.login)  # counted before the password is checked
  if wait is not None:
    raise Problem(429, 'Too many attempts', f'retry in {wait} seconds', retry_after=wait)

  user = await user_service.find_user_by_email(session, body.email)
  password_ok = await passwords.verify_password(user.password_hash if user is not None else None, body.password)
  if user is None or not password_ok or user.status != UserStatus.ACTIVE or not user.allow_password:
    raise Problem(401, INVALID_CREDENTIALS)

  await throttle.succeeded(session, keys)
  if user.password_hash is not None and passwords.needs_rehash(user.password_hash):
    user.password_hash = await passwords.hash_password(body.password)

  methods = await mfa.methods(session, user)
  if {mfa.MfaMethod.TOTP, mfa.MfaMethod.WEBAUTHN} & set(methods):
    token, user_session = await sessions.create(
      session, user, state=SessionState.MFA_PENDING, method=AuthMethod.PASSWORD, request=request, settings=settings.session
    )
    sessions.set_cookie(response, token, settings.session)
    return LoginResult(status=LoginStatus.MFA_REQUIRED, csrf_token=user_session.csrf_token, mfa_methods=methods)

  token, user_session = await sessions.create(session, user, state=SessionState.ACTIVE, method=AuthMethod.PASSWORD, request=request, settings=settings.session)
  user.last_seen_at = user_session.created_at
  sessions.set_cookie(response, token, settings.session)
  return LoginResult(status=LoginStatus.OK, csrf_token=user_session.csrf_token, restriction=await _restriction(session, user))


async def _pending_session(request: fastapi.Request, session: DbSession) -> UserSession:
  settings = app_state.settings(request)
  check_origin(request)
  cookie = request.cookies.get(sessions.cookie_name(settings.session))
  user_session = await sessions.lookup(session, cookie, settings.session, state=SessionState.MFA_PENDING)
  if user_session is None:
    raise Problem(401, 'Login expired', 'start again with your password')
  request.state.audit_actor_label = f'user:{user_session.user_id}'
  if not hmac.compare_digest(request.headers.get(sessions.CSRF_HEADER, '').encode(), user_session.csrf_token.encode()):
    raise Problem(403, 'CSRF token missing or invalid')
  return user_session


PendingSession = Annotated[UserSession, fastapi.Depends(_pending_session)]


def _mfa_keys(request: fastapi.Request, user_session: UserSession) -> list[str]:
  return [throttle.mfa_key(user_session.user_id), throttle.ip_key(sessions.client_ip(request))]


async def _throttled(request: fastapi.Request, user_session: UserSession) -> None:
  # the second-factor attempt is reserved before the code is checked
  wait = await throttle.reserve(app_state.database(request), _mfa_keys(request, user_session), app_state.settings(request).login)
  if wait is not None:
    raise Problem(429, 'Too many attempts', f'retry in {wait} seconds', retry_after=wait)


async def _complete_mfa(request: fastapi.Request, response: fastapi.Response, session: DbSession, user_session: UserSession, *, ok: bool) -> LoginResult:
  settings = app_state.settings(request)
  if not ok:
    raise Problem(401, 'Invalid code')  # the attempt was counted by _throttled before the code was checked
  await throttle.succeeded(session, _mfa_keys(request, user_session))
  user = await session.get(User, user_session.user_id)
  if user is None or user.status != UserStatus.ACTIVE:
    raise Problem(401, 'Login expired', 'start again with your password')
  token = await sessions.activate(session, user_session, settings.session)
  user.last_seen_at = user_session.last_seen_at
  sessions.set_cookie(response, token, settings.session)
  return LoginResult(status=LoginStatus.OK, csrf_token=user_session.csrf_token, restriction=await _restriction(session, user))


@router.post('/mfa/totp')
async def mfa_totp(body: CodeRequest, request: fastapi.Request, response: fastapi.Response, session: DbSession, user_session: PendingSession) -> LoginResult:
  """Second factor: authenticator app code.

  Args:
    body: The code.
    request: The current request.
    response: Receives the renewed session cookie.
    session: The database session.
    user_session: The pending login.

  Returns:
    The login result.
  """
  await _throttled(request, user_session)
  user = await session.get(User, user_session.user_id)
  ok = user is not None and await mfa.verify_totp(session, app_state.secretbox(request), user, body.code)
  return await _complete_mfa(request, response, session, user_session, ok=ok)


@router.post('/mfa/recovery')
async def mfa_recovery(
  body: CodeRequest, request: fastapi.Request, response: fastapi.Response, session: DbSession, user_session: PendingSession
) -> LoginResult:
  """Second factor: a single-use recovery code.

  Args:
    body: The code.
    request: The current request.
    response: Receives the renewed session cookie.
    session: The database session.
    user_session: The pending login.

  Returns:
    The login result.
  """
  await _throttled(request, user_session)
  user = await session.get(User, user_session.user_id)
  ok = user is not None and await mfa.use_recovery_code(session, user, body.code)
  return await _complete_mfa(request, response, session, user_session, ok=ok)


@router.post('/mfa/webauthn/options')
async def mfa_webauthn_options(request: fastapi.Request, session: DbSession, user_session: PendingSession) -> dict[str, Any]:
  """Second factor: options for navigator.credentials.get().

  Args:
    request: The current request.
    session: The database session.
    user_session: The pending login.

  Returns:
    The WebAuthn request options.

  Raises:
    Problem: 401 if the login expired.
  """
  user = await session.get(User, user_session.user_id)
  if user is None:
    raise Problem(401, 'Login expired')
  challenge, options = await mfa.authentication_options(session, app_state.settings(request).webauthn, user)
  user_session.webauthn_challenge = challenge
  return options


@router.post('/mfa/webauthn/verify')
async def mfa_webauthn_verify(
  body: WebAuthnAssertion, request: fastapi.Request, response: fastapi.Response, session: DbSession, user_session: PendingSession
) -> LoginResult:
  """Second factor: verify the security key's assertion.

  Args:
    body: The assertion.
    request: The current request.
    response: Receives the renewed session cookie.
    session: The database session.
    user_session: The pending login.

  Returns:
    The login result.
  """
  await _throttled(request, user_session)
  user = await session.get(User, user_session.user_id)
  challenge, user_session.webauthn_challenge = user_session.webauthn_challenge, None
  await session.commit()  # a challenge is usable once, also when this attempt fails (the failure path rolls back)
  ok = user is not None and await mfa.authenticate(session, app_state.settings(request).webauthn, user, challenge, body.credential)
  return await _complete_mfa(request, response, session, user_session, ok=ok)


@router.post('/logout', status_code=204)
async def logout(request: fastapi.Request, response: fastapi.Response, session: DbSession, principal: AnyPrincipal) -> None:
  """End the current session.

  Args:
    request: The current request.
    response: The session cookie is removed.
    session: The database session.
    principal: The caller.
  """
  if principal.session_id is not None:
    user_session = await session.get(UserSession, principal.session_id)
    if user_session is not None:
      sessions.revoke(user_session)
  sessions.clear_cookie(response, app_state.settings(request).session)


@router.get('/me')
async def me(session: DbSession, principal: AnyPrincipal) -> Me:
  """The logged-in user, their permissions, the CSRF token and any pending action.

  Args:
    session: The database session.
    principal: The caller.

  Returns:
    The user.
  """
  user = await user_service.get_user(session, principal.id)
  user_session = await session.get(UserSession, principal.session_id) if principal.session_id is not None else None
  return Me(
    id=str(user.id),
    email=user.email,
    full_name=user.full_name,
    permissions=sorted(principal.permissions),
    csrf_token=user_session.csrf_token if user_session is not None else '',
    restriction=principal.restriction,
    auth_method=user_session.auth_method if user_session is not None else AuthMethod.PASSWORD,
    mfa_required=await mfa.mfa_required(session, user),
    mfa_methods=await mfa.methods(session, user),
  )
