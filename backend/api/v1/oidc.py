"""Single sign-on: login redirect and callback, self-service linking, identities and claim -> role mappings."""

import datetime as dt
import hmac
import logging
import urllib.parse
import uuid
from typing import Annotated

import fastapi
import fastapi.responses
import pydantic
import sqlalchemy as sa

from backend.api import state as app_state
from backend.api.problems import Problem
from backend.api.v1.schemas import Strict
from backend.auth import confirmation, sessions
from backend.auth.confirmation import ConfirmationMethod, ConfirmedPrincipal
from backend.auth.oidc import CLOCK_LEEWAY_SECONDS, OidcClaims, OidcClient, OidcError, hash_state
from backend.auth.permissions import GlobalPermission
from backend.auth.principal import Principal, SessionPrincipal, require
from backend.db.base import utcnow
from backend.db.engine import DbSession
from backend.db.models import AuthMethod, OidcIdentity, OidcLoginState, OidcPurpose, OidcRoleMapping, SessionState, User, UserSession
from backend.services import oidc_accounts
from backend.services import users as user_service
from backend.settings import Settings

logger = logging.getLogger(__name__)

router = fastapi.APIRouter(tags=['oidc'])

STATE_LIFETIME = dt.timedelta(minutes=10)
UserManager = Annotated[Principal, fastapi.Depends(require(GlobalPermission.USER_MANAGE))]


class Providers(pydantic.BaseModel):
  """Login methods offered on the login page.

  Attributes:
    password: Password login.
    oidc: Single sign-on.
    oidc_display_name: Label of the single sign-on button.
  """

  password: bool
  oidc: bool
  oidc_display_name: str | None


class LinkStart(pydantic.BaseModel):
  """Where to send the browser to connect the provider account.

  Attributes:
    url: The provider's authorization URL.
  """

  url: str


class IdentityOut(pydantic.BaseModel):
  """A linked provider account.

  Attributes:
    id: The identity.
    issuer: The provider.
    subject: The user's id at the provider.
    linked_via: How it was linked.
    created_at: When it was linked.
    last_login_at: Last login through it.
  """

  id: uuid.UUID
  issuer: str
  subject: str
  linked_via: str
  created_at: dt.datetime
  last_login_at: dt.datetime | None

  @classmethod
  def of(cls, identity: OidcIdentity) -> 'IdentityOut':
    """Build from a model.

    Args:
      identity: The identity.

    Returns:
      The API representation.
    """
    return cls.model_validate(identity, from_attributes=True)


class MappingIn(Strict):
  """Map a value of the roles claim to a role.

  Attributes:
    claim_value: Value of the roles claim.
    role_id: The role.
  """

  claim_value: Annotated[str, pydantic.StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
  role_id: uuid.UUID


class MappingOut(pydantic.BaseModel):
  """A claim -> role mapping.

  Attributes:
    id: The mapping.
    claim_value: Value of the roles claim.
    role_id: The role.
    role_name: The role's name.
  """

  id: uuid.UUID
  claim_value: str
  role_id: uuid.UUID
  role_name: str

  @classmethod
  def of(cls, mapping: OidcRoleMapping) -> 'MappingOut':
    """Build from a model.

    Args:
      mapping: The mapping.

    Returns:
      The API representation.
    """
    return cls(id=mapping.id, claim_value=mapping.claim_value, role_id=mapping.role_id, role_name=mapping.role.name)


def _client(request: fastapi.Request) -> OidcClient:
  client = app_state.oidc(request)
  if client is None:
    raise Problem(404, 'Single sign-on is not enabled')
  return client


def _state_cookie(settings: Settings) -> str:
  return '__Host-horae_oidc' if settings.session.cookie_secure else 'horae_oidc'


async def _begin(
  request: fastapi.Request, session: DbSession, purpose: OidcPurpose, user_id: uuid.UUID | None, session_id: uuid.UUID | None = None
) -> tuple[str, str]:
  authorization = await _client(request).authorization_request(sign_in_again=purpose == OidcPurpose.CONFIRM)
  await session.execute(sa.delete(OidcLoginState).where(OidcLoginState.expires_at < utcnow()))
  session.add(
    OidcLoginState(
      state_hash=hash_state(authorization.state),
      nonce=authorization.nonce,
      code_verifier=authorization.code_verifier,
      purpose=purpose,
      user_id=user_id,
      session_id=session_id,
      expires_at=utcnow() + STATE_LIFETIME,
    )
  )
  return authorization.url, authorization.state


def _set_state_cookie(response: fastapi.Response, settings: Settings, state: str) -> None:
  # SameSite=Lax: the provider's redirect back is a cross-site top-level GET, which Strict cookies would not survive
  response.set_cookie(
    _state_cookie(settings), state, max_age=int(STATE_LIFETIME.total_seconds()), path='/', secure=settings.session.cookie_secure, httponly=True, samesite='lax'
  )


def _clear_state_cookie(response: fastapi.Response, settings: Settings) -> None:
  response.delete_cookie(_state_cookie(settings), path='/', secure=settings.session.cookie_secure, httponly=True, samesite='lax')


def _redirect(path: str, **query: str) -> fastapi.responses.RedirectResponse:
  return fastapi.responses.RedirectResponse(path + ('?' + urllib.parse.urlencode(query) if query else ''), status_code=303)


@router.get('/auth/providers')
async def providers(request: fastapi.Request) -> Providers:
  """Login methods (public).

  Args:
    request: The current request.

  Returns:
    The offered login methods.
  """
  enabled = app_state.oidc(request) is not None
  return Providers(password=True, oidc=enabled, oidc_display_name=app_state.settings(request).oidc.display_name if enabled else None)


@router.get('/auth/oidc/login')
async def oidc_login(request: fastapi.Request, session: DbSession) -> fastapi.responses.RedirectResponse:
  """Send the browser to the provider.

  Args:
    request: The current request.
    session: The database session.

  Returns:
    A redirect to the provider (or to the error page).
  """
  try:
    url, state = await _begin(request, session, OidcPurpose.LOGIN, None)
  except OidcError as exc:
    logger.warning('OIDC login start failed: %s', exc)  # provider errors need no traceback
    return _redirect(app_state.settings(request).oidc.error_redirect, error=exc.code)
  response = fastapi.responses.RedirectResponse(url, status_code=303)
  _set_state_cookie(response, app_state.settings(request), state)
  return response


async def _consume_state(request: fastapi.Request, session: DbSession, settings: Settings, state: str) -> OidcLoginState | None:
  # the pending login for `state` if it matches the browser's state cookie and is unexpired; it is deleted (single use)
  cookie_state = request.cookies.get(_state_cookie(settings), '')
  if not state or not cookie_state or not hmac.compare_digest(state.encode(), cookie_state.encode()):
    return None
  pending = await session.get(OidcLoginState, hash_state(state))
  if pending is None:
    return None
  await session.delete(pending)
  await session.flush()
  return pending if pending.expires_at >= utcnow() else None


@router.get('/auth/oidc/callback')
async def oidc_callback(
  request: fastapi.Request,
  session: DbSession,
  state: Annotated[str, fastapi.Query(max_length=200)] = '',
  code: Annotated[str, fastapi.Query(max_length=4096)] = '',
  error: Annotated[str, fastapi.Query(max_length=200)] = '',
) -> fastapi.responses.RedirectResponse:
  """Finish the round trip: check state, redeem the code, validate the ID token, then log in or link.

  Args:
    request: The current request.
    session: The database session.
    state: The state value sent to the provider.
    code: The authorization code.
    error: The provider's error code.

  Returns:
    A redirect to the success or error page.
  """
  settings = app_state.settings(request)
  client = _client(request)

  def fail(error_code: str, message: str) -> fastapi.responses.RedirectResponse:
    logger.warning('OIDC callback failed (%s): %s', error_code, message)
    response = _redirect(settings.oidc.error_redirect, error=error_code)
    _clear_state_cookie(response, settings)
    return response

  pending = await _consume_state(request, session, settings, state)
  if pending is None:
    return fail('invalid_state', 'state missing, expired or not matching the browser cookie')
  if error or not code:
    await session.commit()
    return fail('provider_denied' if error else 'invalid_request', f'provider returned error {error!r}' if error else 'no code')

  link_target = None
  if pending.purpose == OidcPurpose.LINK:
    link_target = await session.get(User, pending.user_id) if pending.user_id is not None else None
    if link_target is None:
      await session.commit()
      return fail('invalid_state', 'link target vanished')

  try:
    claims = await client.exchange_code(code, code_verifier=pending.code_verifier, nonce=pending.nonce)
    if pending.purpose != OidcPurpose.LOGIN:  # the user is signed in already
      if link_target is not None:
        await oidc_accounts.link_identity(session, link_target, claims)
      else:
        await _confirm(session, pending, claims)
      await session.commit()
      response = _redirect(settings.oidc.success_redirect, **({'linked': '1'} if link_target is not None else {'confirmed': '1'}))
      _clear_state_cookie(response, settings)
      return response
    user = await oidc_accounts.resolve_login(session, claims, settings.oidc, settings.dav)
  except OidcError as exc:
    if exc.code == 'account_pending':
      await session.commit()  # keep the newly provisioned (blocked) account so an admin can enable it
    else:
      await session.rollback()
      await session.execute(sa.delete(OidcLoginState).where(OidcLoginState.state_hash == hash_state(state)))
      await session.commit()
    return fail(exc.code, str(exc))

  token, _user_session = await sessions.create(session, user, state=SessionState.ACTIVE, method=AuthMethod.OIDC, request=request, settings=settings.session)
  user.last_seen_at = utcnow()
  response = _redirect(settings.oidc.success_redirect)
  sessions.set_cookie(response, token, settings.session)
  _clear_state_cookie(response, settings)
  return response


async def _confirm(session: DbSession, pending: OidcLoginState, claims: OidcClaims) -> None:
  # the provider's word that the person signed in just now, not that it still remembers them
  started = pending.expires_at - STATE_LIFETIME
  if not await oidc_accounts.belongs_to(session, claims, pending.user_id):
    raise OidcError('other_account', 'signed in at the provider with an account that is not linked to this user')
  if claims.auth_time is None or claims.auth_time < started.timestamp() - CLOCK_LEEWAY_SECONDS:
    raise OidcError('not_fresh', f'the provider did not ask to sign in again (auth_time {claims.auth_time})')
  user_session = await session.get(UserSession, pending.session_id) if pending.session_id is not None else None
  if user_session is None or user_session.user_id != pending.user_id or user_session.revoked_at is not None or user_session.expires_at <= utcnow():
    raise OidcError('invalid_state', 'the session to confirm has ended')
  user_session.confirmed_at = utcnow()


@router.post('/me/confirmation/oidc')
async def start_confirmation(request: fastapi.Request, session: DbSession, principal: SessionPrincipal, response: fastapi.Response) -> LinkStart:
  """Confirm a sensitive change by signing in at the provider again; navigate the browser to the returned URL.

  Args:
    request: The current request.
    session: The database session.
    principal: The caller.
    response: Receives the state cookie.

  Returns:
    The provider URL.

  Raises:
    Problem: 409 if no account of the provider is linked, 502 if the provider is unavailable.
  """
  settings = app_state.settings(request)
  if ConfirmationMethod.OIDC not in await confirmation.methods(session, await user_service.get_user(session, principal.id), settings):
    raise Problem(409, 'Conflict', 'this account cannot confirm that way')
  try:
    url, state = await _begin(request, session, OidcPurpose.CONFIRM, principal.id, principal.session_id)
  except OidcError as exc:
    raise Problem(502, 'Provider unavailable', exc.code) from exc
  _set_state_cookie(response, settings, state)
  return LinkStart(url=url)


@router.post('/me/oidc/link')
async def start_link(request: fastapi.Request, session: DbSession, principal: ConfirmedPrincipal, response: fastapi.Response) -> LinkStart:
  """Connect a provider account to the logged-in user; navigate the browser to the returned URL.

  Args:
    request: The current request.
    session: The database session.
    principal: The caller.
    response: Receives the state cookie.

  Returns:
    The provider URL.

  Raises:
    Problem: 502 if the provider is unavailable.
  """
  try:
    url, state = await _begin(request, session, OidcPurpose.LINK, principal.id)
  except OidcError as exc:
    raise Problem(502, 'Provider unavailable', exc.code) from exc
  _set_state_cookie(response, app_state.settings(request), state)
  return LinkStart(url=url)


@router.get('/me/oidc')
async def my_identities(session: DbSession, principal: SessionPrincipal) -> list[IdentityOut]:
  """Own linked provider accounts.

  Args:
    session: The database session.
    principal: The caller.

  Returns:
    The identities.
  """
  return [IdentityOut.of(identity) for identity in await oidc_accounts.identities(session, principal.id)]


@router.delete('/me/oidc/{identity_id}', status_code=204)
async def unlink_mine(identity_id: uuid.UUID, session: DbSession, principal: ConfirmedPrincipal) -> None:
  """Disconnect an own provider account.

  Args:
    identity_id: The identity.
    session: The database session.
    principal: The caller, confirmed a moment ago.
  """
  await oidc_accounts.unlink(session, principal, await user_service.get_user(session, principal.id), identity_id)


@router.get('/users/{user_id}/oidc-identities')
async def user_identities(user_id: uuid.UUID, session: DbSession, _actor: UserManager) -> list[IdentityOut]:
  """Provider accounts of a user.

  Args:
    user_id: The user.
    session: The database session.
    _actor: A user manager.

  Returns:
    The identities.
  """
  user = await user_service.get_user(session, user_id)
  return [IdentityOut.of(identity) for identity in await oidc_accounts.identities(session, user.id)]


@router.delete('/users/{user_id}/oidc-identities/{identity_id}', status_code=204)
async def unlink_user(user_id: uuid.UUID, identity_id: uuid.UUID, session: DbSession, actor: UserManager) -> None:
  """Disconnect a user's provider account.

  Args:
    user_id: The user.
    identity_id: The identity.
    session: The database session.
    actor: A user manager.
  """
  await oidc_accounts.unlink(session, actor, await user_service.get_user(session, user_id), identity_id)


@router.get('/oidc/role-mappings')
async def list_mappings(session: DbSession, _actor: UserManager) -> list[MappingOut]:
  """All claim -> role mappings.

  Args:
    session: The database session.
    _actor: A user manager.

  Returns:
    The mappings.
  """
  return [MappingOut.of(row) for row in await oidc_accounts.list_mappings(session)]


@router.post('/oidc/role-mappings', status_code=201)
async def create_mapping(body: MappingIn, session: DbSession, actor: UserManager) -> MappingOut:
  """Add a mapping (applied at each user's next OIDC login).

  Args:
    body: Claim value and role.
    session: The database session.
    actor: A user manager.

  Returns:
    The mapping.
  """
  return MappingOut.of(await oidc_accounts.create_mapping(session, actor, body.claim_value, body.role_id))


@router.delete('/oidc/role-mappings/{mapping_id}', status_code=204)
async def delete_mapping(mapping_id: uuid.UUID, session: DbSession, actor: UserManager) -> None:
  """Remove a mapping.

  Args:
    mapping_id: The mapping.
    session: The database session.
    actor: A user manager.
  """
  await oidc_accounts.delete_mapping(session, actor, mapping_id)
