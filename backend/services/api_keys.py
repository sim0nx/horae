"""Creating, listing and revoking API keys of users and service accounts; service account management.

A key never has more than its owner; it can be narrowed to some global permissions and to reading.
"""

import datetime as dt
import uuid

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.problems import Problem
from backend.auth import api_keys
from backend.auth.permissions import GlobalPermission, expand
from backend.auth.principal import Principal, PrincipalKind
from backend.db.base import utcnow
from backend.db.models import ApiKey, Role, ServiceAccount, ServiceAccountRole, ServiceAccountStatus, User
from backend.services import principals
from backend.services import users as user_service
from backend.settings import ApiKeySettings


def _expiry(expires_in_days: int | None, settings: ApiKeySettings) -> dt.datetime | None:
  if expires_in_days is None:
    if not settings.allow_non_expiring:
      raise Problem(422, 'Expiry required', 'keys must have an expiry date')
    return None
  if settings.max_lifetime_days is not None and expires_in_days > settings.max_lifetime_days:
    raise Problem(422, 'Expiry too long', f'keys must expire within {settings.max_lifetime_days} days')
  return utcnow() + dt.timedelta(days=expires_in_days)


async def create_for_user(
  session: AsyncSession,
  actor: Principal,
  user: User,
  *,
  name: str,
  expires_in_days: int | None,
  permissions: set[GlobalPermission] | None,
  settings: ApiKeySettings,
  read_only: bool = False,
) -> tuple[ApiKey, str]:
  """Create a key for the actor themselves.

  Args:
    session: The database session.
    actor: The user creating it.
    user: The owner (must be the actor).
    name: Label.
    expires_in_days: Lifetime; None = never expires (if allowed).
    permissions: Restriction to a subset of the owner's global permissions; None = all of them.
    settings: API key policy.
    read_only: The key can only read.

  Returns:
    The row and the token (shown once).

  Raises:
    Problem: 403 for another user's key or permissions the user does not hold, 422 for a disallowed expiry.
  """
  if actor.id != user.id:
    raise Problem(403, 'Permission denied', 'users create their own API keys')
  if permissions is not None:
    user_service.ensure_can_grant(actor, permissions)
  return await _create(session, name=name, expires_at=_expiry(expires_in_days, settings), permissions=permissions, read_only=read_only, owner_user_id=user.id)


async def create_for_service_account(
  session: AsyncSession,
  account: ServiceAccount,
  *,
  name: str,
  expires_in_days: int | None,
  settings: ApiKeySettings,
  read_only: bool = False,
) -> tuple[ApiKey, str]:
  """Create a key for a service account (its access comes from its global roles and grants).

  Args:
    session: The database session.
    account: The owner.
    name: Label.
    expires_in_days: Lifetime; None = never expires (if allowed).
    settings: API key policy.
    read_only: The key can only read.

  Returns:
    The row and the token (shown once).
  """
  return await _create(
    session, name=name, expires_at=_expiry(expires_in_days, settings), permissions=None, read_only=read_only, owner_service_account_id=account.id
  )


async def _create(
  session: AsyncSession,
  *,
  name: str,
  expires_at: dt.datetime | None,
  permissions: set[GlobalPermission] | None,
  read_only: bool = False,
  owner_user_id: uuid.UUID | None = None,
  owner_service_account_id: uuid.UUID | None = None,
) -> tuple[ApiKey, str]:
  new_key = api_keys.generate()
  row = ApiKey(
    key_id=new_key.key_id,
    secret_hash=new_key.secret_hash,
    name=name,
    permissions=sorted(permissions) if permissions is not None else None,
    read_only=read_only,
    expires_at=expires_at,
    owner_user_id=owner_user_id,
    owner_service_account_id=owner_service_account_id,
  )
  session.add(row)
  await session.flush()
  return row, new_key.token


async def list_keys(session: AsyncSession, *, user_id: uuid.UUID | None = None, service_account_id: uuid.UUID | None = None) -> list[ApiKey]:
  """Keys of one owner, newest first (revoked ones included).

  Args:
    session: The database session.
    user_id: The owning user.
    service_account_id: The owning service account.

  Returns:
    The keys.
  """
  query = sa.select(ApiKey).order_by(ApiKey.created_at.desc(), ApiKey.id.desc())
  query = query.where(ApiKey.owner_user_id == user_id) if user_id is not None else query.where(ApiKey.owner_service_account_id == service_account_id)
  return list((await session.scalars(query)).all())


async def revoke(session: AsyncSession, key_id: uuid.UUID, *, user_id: uuid.UUID | None = None, service_account_id: uuid.UUID | None = None) -> ApiKey:
  """Revoke a key of the given owner (idempotent).

  Args:
    session: The database session.
    key_id: The key's row id.
    user_id: The owning user.
    service_account_id: The owning service account.

  Returns:
    The key.

  Raises:
    Problem: 404 if the key does not exist or has another owner.
  """
  row = await session.get(ApiKey, key_id)
  if (
    row is None
    or (user_id is not None and row.owner_user_id != user_id)
    or (service_account_id is not None and row.owner_service_account_id != service_account_id)
  ):
    raise Problem(404, 'API key not found')
  if row.revoked_at is None:
    row.revoked_at = utcnow()
  await session.flush()
  return row


# --- service accounts ------------------------------------------------------------------------------------------------


async def get_service_account(session: AsyncSession, account_id: uuid.UUID) -> ServiceAccount:
  """Load a service account.

  Args:
    session: The database session.
    account_id: Its id.

  Returns:
    The service account.

  Raises:
    Problem: 404 if it does not exist.
  """
  account = await session.get(ServiceAccount, account_id)
  if account is None:
    raise Problem(404, 'Service account not found')
  return account


def ensure_can_manage_account(actor: Principal, account: ServiceAccount) -> None:
  """A user manager must not take over a service account that is more privileged than themselves.

  Creating a key for it, changing or deleting it would hand over (or tamper with) those privileges.

  Args:
    actor: The manager.
    account: The service account.

  Raises:
    Problem: 403 if the account holds global permissions the actor lacks.
  """
  if not expand(account.global_permissions) <= actor.permissions:
    raise Problem(403, 'Permission denied', 'the service account holds permissions you do not have')


def _set_roles(account: ServiceAccount, roles: list[Role]) -> None:
  wanted = {role.id: role for role in roles}
  for assignment in list(account.role_assignments):
    if assignment.role_id not in wanted:
      account.role_assignments.remove(assignment)
  existing = {assignment.role_id for assignment in account.role_assignments}
  for role_id, role in wanted.items():
    if role_id not in existing:
      account.role_assignments.append(ServiceAccountRole(role_id=role.id, role=role))


async def create_service_account(
  session: AsyncSession, actor: Principal, *, name: str, description: str, role_ids: list[uuid.UUID] | None = None
) -> ServiceAccount:
  """Create a service account.

  Args:
    session: The database session.
    actor: Who creates it.
    name: Unique name.
    description: What it is used for.
    role_ids: Global roles (e.g. resource-manager); nobody grants more than they hold.

  Returns:
    The service account.

  Raises:
    Problem: 403 when granting more than the actor holds, 409 for a taken name.
  """
  roles = await user_service.get_roles(session, role_ids or [])
  user_service.ensure_can_grant(actor, (permission for role in roles for permission in role.permissions))
  if await session.scalar(sa.select(ServiceAccount).where(ServiceAccount.name == name)) is not None:
    raise Problem(409, 'Conflict', 'a service account with this name exists')
  account = ServiceAccount(name=name, description=description, created_by=actor.id if actor.kind == PrincipalKind.USER else None)
  _set_roles(account, roles)
  session.add(account)
  await session.flush()
  await principals.create_for_service_account(session, account)
  await session.refresh(account, ['role_assignments'])  # loaded now, never lazily outside the async context
  return account


async def update_service_account(
  session: AsyncSession,
  actor: Principal,
  account: ServiceAccount,
  *,
  description: str | None,
  status: ServiceAccountStatus | None,
  role_ids: list[uuid.UUID] | None = None,
) -> ServiceAccount:
  """Change description, status (disabled accounts' keys stop working) or global roles.

  Args:
    session: The database session.
    actor: Who changes it.
    account: The service account.
    description: New description.
    status: New status.
    role_ids: New global roles; None = unchanged.

  Returns:
    The service account.

  Raises:
    Problem: 403 when the account or the new roles hold more than the actor.
  """
  ensure_can_manage_account(actor, account)
  if role_ids is not None:
    roles = await user_service.get_roles(session, role_ids)
    user_service.ensure_can_grant(actor, (permission for role in roles for permission in role.permissions))
    _set_roles(account, roles)
  if description is not None:
    account.description = description
  if status is not None:
    account.status = status
  await session.flush()
  return account


async def delete_service_account(session: AsyncSession, account: ServiceAccount) -> None:
  """Delete a service account, its keys and group memberships.

  Args:
    session: The database session.
    account: The service account.
  """
  await session.delete(account)
  await session.flush()
