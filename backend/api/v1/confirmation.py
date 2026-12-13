"""Confirming who sits at the browser (`/me/confirmation/*`), see `backend.auth.confirmation`."""

from typing import Annotated, Any

import fastapi
import pydantic

from backend.api import state as app_state
from backend.api.problems import Problem
from backend.api.v1.schemas import Password, Strict
from backend.auth import confirmation, mfa, passwords, sessions, throttle
from backend.auth.confirmation import ConfirmationMethod
from backend.auth.principal import SessionPrincipal
from backend.db.base import utcnow
from backend.db.engine import DbSession
from backend.db.models import User, UserSession
from backend.services import users as user_service

router = fastapi.APIRouter(prefix='/me/confirmation', tags=['me'])


class Confirmation(pydantic.BaseModel):
  """State of the confirmation.

  Attributes:
    confirmed: Sensitive changes are allowed for now.
    methods: What the account can confirm with.
  """

  confirmed: bool
  methods: list[ConfirmationMethod]


class PasswordProof(Strict):
  """The account password.

  Attributes:
    password: The password.
  """

  password: Password


class CodeProof(Strict):
  """A code of the authenticator app.

  Attributes:
    code: The code.
  """

  code: Annotated[str, pydantic.StringConstraints(strip_whitespace=True, min_length=1, max_length=16)]


class KeyProof(Strict):
  """The `PublicKeyCredential` returned by navigator.credentials.get(), JSON-encoded.

  Attributes:
    credential: The credential.
  """

  credential: dict[str, Any]


async def _current(session: DbSession, principal: SessionPrincipal) -> tuple[User, UserSession]:
  user_session = await session.get(UserSession, principal.session_id) if principal.session_id is not None else None
  if user_session is None:
    raise Problem(400, 'A browser session is required')
  return await user_service.get_user(session, principal.id), user_session


Current = Annotated[tuple[User, UserSession], fastapi.Depends(_current)]


async def _offered(request: fastapi.Request, session: DbSession, user: User, method: ConfirmationMethod) -> None:
  if method not in await confirmation.methods(session, user, app_state.settings(request)):
    raise Problem(409, 'Conflict', 'this account cannot confirm that way')


async def _reserve(request: fastapi.Request, user_session: UserSession) -> list[str]:
  # counted before the proof is checked, per session and per address; never in the `mfa:` bucket of the account,
  # which a stolen session could otherwise fill to lock the owner out of signing in
  keys = [throttle.confirm_key(user_session.id), throttle.ip_key(sessions.client_ip(request))]
  wait = await throttle.reserve(app_state.database(request), keys, app_state.settings(request).login)
  if wait is not None:
    raise Problem(429, 'Too many attempts', f'retry in {wait} seconds', retry_after=wait)
  return keys


async def _finish(session: DbSession, user_session: UserSession, keys: list[str], *, ok: bool, message: str) -> None:
  if not ok:
    raise Problem(403, 'Not confirmed', message)
  await throttle.succeeded(session, keys)
  user_session.confirmed_at = utcnow()


@router.get('')
async def state(request: fastapi.Request, session: DbSession, current: Current) -> Confirmation:
  """Whether sensitive changes are allowed now, and how to confirm.

  Args:
    request: The current request.
    session: The database session.
    current: The user and the session.

  Returns:
    The state.
  """
  user, user_session = current
  return Confirmation(confirmed=confirmation.is_confirmed(user_session), methods=await confirmation.methods(session, user, app_state.settings(request)))


@router.post('/password', status_code=204)
async def confirm_password(body: PasswordProof, request: fastapi.Request, session: DbSession, current: Current) -> None:
  """Confirm with the account password.

  Args:
    body: The password.
    request: The current request.
    session: The database session.
    current: The user and the session.
  """
  user, user_session = current
  await _offered(request, session, user, ConfirmationMethod.PASSWORD)
  keys = await _reserve(request, user_session)
  ok = await passwords.verify_password(user.password_hash, body.password)
  await _finish(session, user_session, keys, ok=ok, message='the password is wrong')


@router.post('/totp', status_code=204)
async def confirm_totp(body: CodeProof, request: fastapi.Request, session: DbSession, current: Current) -> None:
  """Confirm with a code of the authenticator app.

  Args:
    body: The code.
    request: The current request.
    session: The database session.
    current: The user and the session.
  """
  user, user_session = current
  await _offered(request, session, user, ConfirmationMethod.TOTP)
  keys = await _reserve(request, user_session)
  ok = await mfa.verify_totp(session, app_state.secretbox(request), user, body.code)
  await _finish(session, user_session, keys, ok=ok, message='the code is wrong or was used already; wait for the next one')


@router.post('/webauthn/options')
async def webauthn_options(request: fastapi.Request, session: DbSession, current: Current) -> dict[str, Any]:
  """Options for navigator.credentials.get().

  Args:
    request: The current request.
    session: The database session.
    current: The user and the session.

  Returns:
    The WebAuthn request options.
  """
  user, user_session = current
  await _offered(request, session, user, ConfirmationMethod.WEBAUTHN)
  user_session.webauthn_challenge, options = await mfa.authentication_options(session, app_state.settings(request).webauthn, user)
  return options


@router.post('/webauthn/verify', status_code=204)
async def webauthn_verify(body: KeyProof, request: fastapi.Request, session: DbSession, current: Current) -> None:
  """Confirm with a security key.

  Args:
    body: The assertion.
    request: The current request.
    session: The database session.
    current: The user and the session.
  """
  user, user_session = current
  await _offered(request, session, user, ConfirmationMethod.WEBAUTHN)
  challenge, user_session.webauthn_challenge = user_session.webauthn_challenge, None
  await session.commit()  # a challenge is usable once, also when this attempt fails (the failure path rolls back)
  keys = await _reserve(request, user_session)
  ok = await mfa.authenticate(session, app_state.settings(request).webauthn, user, challenge, body.credential)
  await _finish(session, user_session, keys, ok=ok, message='the security key was not accepted')
