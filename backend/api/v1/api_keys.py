"""API keys of the logged-in user (`/me/api-keys`), of other users (admin) and service accounts (`/service-accounts`)."""

import datetime as dt
import uuid
from typing import Annotated

import fastapi
import pydantic
import sqlalchemy as sa

from backend.api import state as app_state
from backend.api.v1.schemas import Description, Identifier, RoleRef, Strict
from backend.auth.confirmation import ConfirmedUser
from backend.auth.permissions import GlobalPermission, expand
from backend.auth.principal import CurrentPrincipal, Principal, require, require_session
from backend.db.engine import DbSession
from backend.db.models import ApiKey, ServiceAccount, ServiceAccountStatus
from backend.services import api_keys as key_service
from backend.services import users as user_service

router = fastapi.APIRouter(tags=['api-keys'])

UserManager = Annotated[Principal, fastapi.Depends(require(GlobalPermission.USER_MANAGE))]
KeyName = Annotated[str, pydantic.StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
ExpiresInDays = Annotated[int, pydantic.Field(ge=1, le=3650)]


def _session_only(principal: CurrentPrincipal) -> Principal:
  # credentials are only created and managed from an unrestricted browser session, never with another API key
  return require_session(principal)


SessionUser = Annotated[Principal, fastapi.Depends(_session_only)]


class KeyCreate(Strict):
  """New API key.

  Attributes:
    name: Label.
    expires_in_days: Lifetime; omit for a key that never expires (if allowed).
    permissions: Narrows the owner's global permissions; omit for all of them.
    read_only: The key can only read (DAV and API).
  """

  name: KeyName
  expires_in_days: ExpiresInDays | None = None
  permissions: set[GlobalPermission] | None = None
  read_only: bool = False


class ServiceKeyCreate(Strict):
  """New service account key.

  Attributes:
    name: Label.
    expires_in_days: Lifetime; omit for a key that never expires (if allowed).
    read_only: The key can only read (DAV and API).
  """

  name: KeyName
  expires_in_days: ExpiresInDays | None = None
  read_only: bool = False


class KeyOut(pydantic.BaseModel):
  """An API key (never the secret).

  Attributes:
    id: The key's row id.
    key_id: Public part of the token.
    name: Label.
    permissions: Restriction of the owner's global permissions; None = all of them.
    read_only: The key can only read.
    created_at: When it was created.
    expires_at: End of validity.
    last_used_at: Last use.
    last_used_ip: Client address of the last use.
    revoked_at: When it was revoked.
  """

  id: uuid.UUID
  key_id: str
  name: str
  permissions: list[GlobalPermission] | None
  read_only: bool
  created_at: dt.datetime
  expires_at: dt.datetime | None
  last_used_at: dt.datetime | None
  last_used_ip: str | None
  revoked_at: dt.datetime | None

  @classmethod
  def of(cls, row: ApiKey) -> 'KeyOut':
    """Build from a model.

    Args:
      row: The key.

    Returns:
      The API representation.
    """
    return cls.model_validate(row, from_attributes=True)


class KeyCreated(KeyOut):
  """A new key.

  Attributes:
    token: The full token, shown only in this response.
  """

  token: str


class ServiceAccountCreate(Strict):
  """New service account.

  Attributes:
    name: Unique name.
    description: What it is used for.
    role_ids: Global roles (e.g. resource-manager).
  """

  name: Identifier
  description: Description = ''
  role_ids: list[uuid.UUID] = pydantic.Field(default_factory=list)


class ServiceAccountUpdate(Strict):
  """Change a service account.

  Attributes:
    description: New description.
    status: Disable to stop all its keys.
    role_ids: New global roles; None = unchanged.
  """

  description: Description | None = None
  status: ServiceAccountStatus | None = None
  role_ids: list[uuid.UUID] | None = None


class ServiceAccountOut(pydantic.BaseModel):
  """A service account.

  Attributes:
    id: The service account.
    name: Unique name.
    description: What it is used for.
    status: Active or disabled.
    created_at: When it was created.
    last_seen_at: Last authenticated request.
    roles: Global roles.
    permissions: Effective global permissions (from the roles).
  """

  id: uuid.UUID
  name: str
  description: str
  status: ServiceAccountStatus
  created_at: dt.datetime
  last_seen_at: dt.datetime | None
  roles: list[RoleRef]
  permissions: list[GlobalPermission]

  @classmethod
  def of(cls, row: ServiceAccount) -> 'ServiceAccountOut':
    """Build from a model.

    Args:
      row: The service account.

    Returns:
      The API representation.
    """
    return cls(
      id=row.id,
      name=row.name,
      description=row.description,
      status=row.status,
      created_at=row.created_at,
      last_seen_at=row.last_seen_at,
      roles=[RoleRef(id=role.id, name=role.name) for role in sorted(row.roles, key=lambda role: role.name)],
      permissions=sorted(expand(row.global_permissions)),
    )


class KeyPolicy(pydantic.BaseModel):
  """What the server accepts for new keys (the key dialogs adapt to it).

  Attributes:
    allow_non_expiring: Keys may be created without an expiry date.
    max_lifetime_days: Upper bound for the lifetime; None = no bound.
  """

  allow_non_expiring: bool
  max_lifetime_days: int | None


def _created(row: ApiKey, token: str) -> KeyCreated:
  return KeyCreated(**KeyOut.of(row).model_dump(), token=token)


@router.get('/me/api-keys/policy')
async def key_policy(request: fastapi.Request, _principal: SessionUser) -> KeyPolicy:
  """Expiry rules for new API keys.

  Args:
    request: The current request.
    _principal: A browser session.

  Returns:
    The policy.
  """
  settings = app_state.settings(request).api_keys
  return KeyPolicy(allow_non_expiring=settings.allow_non_expiring, max_lifetime_days=settings.max_lifetime_days)


# --- own keys --------------------------------------------------------------------------------------------------------


@router.get('/me/api-keys')
async def my_keys(session: DbSession, principal: SessionUser) -> list[KeyOut]:
  """Own API keys.

  Args:
    session: The database session.
    principal: The caller.

  Returns:
    The keys, newest first.
  """
  return [KeyOut.of(row) for row in await key_service.list_keys(session, user_id=principal.id)]


@router.post('/me/api-keys', status_code=201)
async def create_my_key(body: KeyCreate, request: fastapi.Request, session: DbSession, principal: ConfirmedUser) -> KeyCreated:
  """Create an own API key; the token is shown once.

  Args:
    body: The new key.
    request: The current request.
    session: The database session.
    principal: The caller.

  Returns:
    The key with its token.
  """
  row, token = await key_service.create_for_user(
    session,
    principal,
    await user_service.get_user(session, principal.id),
    name=body.name,
    expires_in_days=body.expires_in_days,
    permissions=body.permissions,
    read_only=body.read_only,
    settings=app_state.settings(request).api_keys,
  )
  return _created(row, token)


@router.delete('/me/api-keys/{key_id}', status_code=204)
async def revoke_my_key(key_id: uuid.UUID, session: DbSession, principal: SessionUser) -> None:
  """Revoke an own API key.

  Args:
    key_id: The key's row id.
    session: The database session.
    principal: The caller.
  """
  await key_service.revoke(session, key_id, user_id=principal.id)


# --- other users' keys (admin) ---------------------------------------------------------------------------------------


@router.get('/users/{user_id}/api-keys')
async def user_keys(user_id: uuid.UUID, session: DbSession, _actor: UserManager) -> list[KeyOut]:
  """API keys of a user.

  Args:
    user_id: The user.
    session: The database session.
    _actor: A user manager.

  Returns:
    The keys, newest first.
  """
  user = await user_service.get_user(session, user_id)
  user_service.ensure_can_manage(_actor, user)
  return [KeyOut.of(row) for row in await key_service.list_keys(session, user_id=user.id)]


@router.delete('/users/{user_id}/api-keys/{key_id}', status_code=204)
async def revoke_user_key(user_id: uuid.UUID, key_id: uuid.UUID, session: DbSession, actor: UserManager) -> None:
  """Revoke a user's API key.

  Args:
    user_id: The user.
    key_id: The key's row id.
    session: The database session.
    actor: A user manager.
  """
  user_service.ensure_can_manage(actor, await user_service.get_user(session, user_id))
  await key_service.revoke(session, key_id, user_id=user_id)


# --- service accounts ------------------------------------------------------------------------------------------------


@router.get('/service-accounts')
async def list_service_accounts(session: DbSession, _actor: UserManager) -> list[ServiceAccountOut]:
  """All service accounts.

  Args:
    session: The database session.
    _actor: A user manager.

  Returns:
    The service accounts, ordered by name.
  """
  return [ServiceAccountOut.of(row) for row in await session.scalars(sa.select(ServiceAccount).order_by(ServiceAccount.name))]


@router.post('/service-accounts', status_code=201)
async def create_service_account(body: ServiceAccountCreate, session: DbSession, actor: UserManager) -> ServiceAccountOut:
  """Create a service account: global roles here, access to collections through grants.

  Args:
    body: The new service account.
    session: The database session.
    actor: A user manager.

  Returns:
    The service account.
  """
  return ServiceAccountOut.of(await key_service.create_service_account(session, actor, name=body.name, description=body.description, role_ids=body.role_ids))


@router.get('/service-accounts/{account_id}')
async def get_service_account(account_id: uuid.UUID, session: DbSession, _actor: UserManager) -> ServiceAccountOut:
  """Show a service account.

  Args:
    account_id: The service account.
    session: The database session.
    _actor: A user manager.

  Returns:
    The service account.
  """
  return ServiceAccountOut.of(await key_service.get_service_account(session, account_id))


@router.patch('/service-accounts/{account_id}')
async def update_service_account(account_id: uuid.UUID, body: ServiceAccountUpdate, session: DbSession, actor: UserManager) -> ServiceAccountOut:
  """Change a service account (disable it to stop all its keys; global roles).

  Args:
    account_id: The service account.
    body: The changes.
    session: The database session.
    actor: A user manager.

  Returns:
    The service account.
  """
  account = await key_service.get_service_account(session, account_id)
  return ServiceAccountOut.of(
    await key_service.update_service_account(session, actor, account, description=body.description, status=body.status, role_ids=body.role_ids)
  )


@router.delete('/service-accounts/{account_id}', status_code=204)
async def delete_service_account(account_id: uuid.UUID, session: DbSession, actor: UserManager) -> None:
  """Delete a service account and its keys.

  Args:
    account_id: The service account.
    session: The database session.
    actor: A user manager (holding at least the account's permissions).
  """
  account = await key_service.get_service_account(session, account_id)
  key_service.ensure_can_manage_account(actor, account)
  await key_service.delete_service_account(session, account)


@router.get('/service-accounts/{account_id}/api-keys')
async def service_account_keys(account_id: uuid.UUID, session: DbSession, _actor: UserManager) -> list[KeyOut]:
  """API keys of a service account.

  Args:
    account_id: The service account.
    session: The database session.
    _actor: A user manager.

  Returns:
    The keys, newest first.
  """
  account = await key_service.get_service_account(session, account_id)
  return [KeyOut.of(row) for row in await key_service.list_keys(session, service_account_id=account.id)]


@router.post('/service-accounts/{account_id}/api-keys', status_code=201)
async def create_service_account_key(
  *, account_id: uuid.UUID, body: ServiceKeyCreate, request: fastapi.Request, session: DbSession, actor: UserManager, _confirmed: ConfirmedUser
) -> KeyCreated:
  """Create a key for a service account (browser session only, needs a confirmation); the token is shown once.

  Args:
    account_id: The service account.
    body: The new key.
    request: The current request.
    session: The database session.
    actor: A user manager.
    _confirmed: The same, confirmed a moment ago.

  Returns:
    The key with its token.
  """
  account = await key_service.get_service_account(session, account_id)
  key_service.ensure_can_manage_account(actor, account)  # a key carries the account's permissions
  row, token = await key_service.create_for_service_account(
    session, account, name=body.name, expires_in_days=body.expires_in_days, read_only=body.read_only, settings=app_state.settings(request).api_keys
  )
  return _created(row, token)


@router.delete('/service-accounts/{account_id}/api-keys/{key_id}', status_code=204)
async def revoke_service_account_key(account_id: uuid.UUID, key_id: uuid.UUID, session: DbSession, _actor: UserManager) -> None:
  """Revoke a service account key.

  Args:
    account_id: The service account.
    key_id: The key's row id.
    session: The database session.
    _actor: A user manager.
  """
  account = await key_service.get_service_account(session, account_id)
  await key_service.revoke(session, key_id, service_account_id=account.id)
