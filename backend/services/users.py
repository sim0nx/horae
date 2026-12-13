"""User and role management, including the anti-escalation and last-admin rules."""

import re
import uuid
from collections.abc import Iterable

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.problems import Problem
from backend.auth import passwords, sessions
from backend.auth.permissions import BuiltinRole, GlobalPermission, expand
from backend.auth.principal import Principal
from backend.db.base import utcnow
from backend.db.models import ApiKey, Role, RolePermission, RoleSource, User, UserRole, UserStatus
from backend.services import principals
from backend.settings import DavSettings

MAX_EMAIL_LENGTH = 254
MAX_EMAIL_LOCAL_LENGTH = 64
MAX_EMAIL_DOMAIN_LENGTH = 253


def normalize_email(email: str) -> str:
  """Canonical form used for uniqueness and login lookups.

  Args:
    email: The address as typed.

  Returns:
    Stripped and lower-cased.
  """
  return email.strip().lower()


# one rule for the API, the CLI and OIDC provisioning. Syntax only (no DNS); special-use domains such as `.test` or
# `.local` are allowed, because internal installations use them.
_EMAIL_LOCAL = re.compile(r"^[a-z0-9!#$%&'*+/=?^_`{|}~-]+(\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*$")
_EMAIL_DOMAIN_LABEL = re.compile(r'^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$')


def validate_email(email: str) -> str:
  """Check an e-mail address.

  Args:
    email: The address as typed.

  Returns:
    The normalised address.

  Raises:
    ValueError: If it is not a plain `local@domain` address (ASCII, no quotes, no IP literals, at most 254 characters).
  """
  value = normalize_email(email)
  local, at, domain = value.rpartition('@')
  if not at or len(value) > MAX_EMAIL_LENGTH or not 1 <= len(local) <= MAX_EMAIL_LOCAL_LENGTH or not _EMAIL_LOCAL.match(local):
    raise ValueError('not a valid e-mail address')
  if len(domain) > MAX_EMAIL_DOMAIN_LENGTH or not all(_EMAIL_DOMAIN_LABEL.match(label) for label in domain.split('.')):
    raise ValueError('not a valid e-mail address (domain)')
  return value


def _checked_email(email: str) -> str:
  try:
    return validate_email(email)
  except ValueError as exc:
    raise Problem(422, 'Validation failed', str(exc)) from exc


# --- lookups ---------------------------------------------------------------------------------------------------------


async def get_user(session: AsyncSession, user_id: uuid.UUID) -> User:
  """Load a user.

  Args:
    session: The database session.
    user_id: The user's id.

  Returns:
    The user.

  Raises:
    Problem: 404 if it does not exist.
  """
  user = await session.get(User, user_id)
  if user is None:
    raise Problem(404, 'User not found')
  return user


async def find_user_by_email(session: AsyncSession, email: str) -> User | None:
  """Look a user up by e-mail (case-insensitive).

  Args:
    session: The database session.
    email: The address.

  Returns:
    The user, if any.
  """
  return await session.scalar(sa.select(User).where(User.email == normalize_email(email)))


async def get_role(session: AsyncSession, role_id: uuid.UUID) -> Role:
  """Load a role.

  Args:
    session: The database session.
    role_id: The role's id.

  Returns:
    The role.

  Raises:
    Problem: 404 if it does not exist.
  """
  role = await session.get(Role, role_id)
  if role is None:
    raise Problem(404, 'Role not found')
  return role


async def get_role_by_name(session: AsyncSession, name: str) -> Role:
  """Load a role by name.

  Args:
    session: The database session.
    name: The role's name.

  Returns:
    The role.

  Raises:
    Problem: 404 if it does not exist.
  """
  role = await session.scalar(sa.select(Role).where(Role.name == name))
  if role is None:
    raise Problem(404, 'Role not found', name)
  return role


async def builtin_role(session: AsyncSession, role: BuiltinRole) -> Role:
  """Load a built-in role.

  Args:
    session: The database session.
    role: Which one.

  Returns:
    The role.
  """
  return await get_role_by_name(session, role.value)


def effective_permissions(user: User) -> frozenset[GlobalPermission]:
  """Global permissions of a user, `admin` expanded.

  Args:
    user: The user.

  Returns:
    The effective permissions.
  """
  return expand(user.global_permissions)


# --- guards ----------------------------------------------------------------------------------------------------------


def ensure_can_grant(actor: Principal, permissions: Iterable[GlobalPermission]) -> None:
  """Nobody grants more than they have.

  Args:
    actor: Who is granting.
    permissions: What is granted.

  Raises:
    Problem: 403 unless the actor holds every given permission.
  """
  missing = expand(set(permissions)) - actor.permissions
  if missing:
    raise Problem(403, 'Permission denied', f'you cannot grant permissions you do not hold: {", ".join(sorted(missing))}')


def ensure_can_manage(actor: Principal, user: User) -> None:
  """A user manager must not take over accounts that are more privileged than themselves.

  Resetting a password, changing the e-mail (OIDC auto-link) or reading the keys of a more privileged user would
  hand over those privileges.

  Args:
    actor: The manager.
    user: The managed user.

  Raises:
    Problem: 403 if the user holds global permissions the actor lacks.
  """
  if not effective_permissions(user) <= actor.permissions:
    raise Problem(403, 'Permission denied', 'the user holds permissions you do not have')


async def active_admin_count(session: AsyncSession, *, excluding: uuid.UUID | None = None) -> int:
  """Number of active users holding `admin`.

  Args:
    session: The database session.
    excluding: A user not to count.

  Returns:
    The count.
  """
  query = (
    sa.select(sa.func.count(sa.distinct(User.id)))
    .join(UserRole, UserRole.user_id == User.id)
    .join(RolePermission, RolePermission.role_id == UserRole.role_id)
    .where(User.status == UserStatus.ACTIVE, RolePermission.permission == GlobalPermission.ADMIN)
  )
  if excluding is not None:
    query = query.where(User.id != excluding)
  return await session.scalar(query) or 0


async def _ensure_not_last_admin(session: AsyncSession, user: User) -> None:
  if GlobalPermission.ADMIN in user.global_permissions and user.status == UserStatus.ACTIVE and await active_admin_count(session, excluding=user.id) == 0:
    raise Problem(409, 'Conflict', 'this would remove the last active admin')


async def _ensure_admin_remains(session: AsyncSession) -> None:
  # checked after the change is flushed; the request transaction is rolled back by the raised Problem
  await session.flush()
  if await active_admin_count(session) == 0:
    raise Problem(409, 'Conflict', 'this would remove the last active admin')


# --- users -----------------------------------------------------------------------------------------------------------


async def _set_password(user: User, password: str, *, must_change: bool, check_policy: bool = True) -> None:
  if check_policy:
    try:
      passwords.check_policy(password, full_name=user.full_name, email=user.email)
    except passwords.PasswordPolicyError as exc:
      raise Problem(422, 'Password rejected', str(exc), problems=exc.problems) from exc
  user.password_hash = await passwords.hash_password(password)
  user.password_changed_at = utcnow()
  user.must_change_password = must_change


def _set_roles(user: User, roles: Iterable[Role]) -> None:
  # only manual assignments are edited here; OIDC-sourced ones are owned by the OIDC role mapping
  manual = {assignment.role_id: assignment for assignment in user.role_assignments if assignment.source == RoleSource.MANUAL}
  wanted = {role.id: role for role in roles}
  for role_id, assignment in manual.items():
    if role_id not in wanted:
      user.role_assignments.remove(assignment)
  existing = {assignment.role_id for assignment in user.role_assignments}
  for role_id, role in wanted.items():
    if role_id not in existing:
      user.role_assignments.append(UserRole(role_id=role.id, role=role, source=RoleSource.MANUAL))


async def get_roles(session: AsyncSession, role_ids: Iterable[uuid.UUID]) -> list[Role]:
  """Load roles by id (duplicates dropped, order kept).

  Args:
    session: The database session.
    role_ids: The roles.

  Returns:
    The roles.
  """
  return [await get_role(session, role_id) for role_id in dict.fromkeys(role_ids)]


async def create_user(
  session: AsyncSession,
  actor: Principal | None,
  *,
  email: str,
  full_name: str,
  password: str | None = None,
  role_ids: Iterable[uuid.UUID] = (),
  allow_password: bool = True,
  allow_oidc: bool = True,
  otp_required: bool = False,
  must_change_password: bool = False,
  check_policy: bool = True,
  dav: DavSettings | None = None,
) -> User:
  """Create a user.

  Args:
    session: The database session.
    actor: Who creates it; None means the CLI (no permission checks).
    email: E-mail address (login name).
    full_name: Display name.
    password: Initial password (None: OIDC only until one is set).
    role_ids: Roles to assign.
    allow_password: Password logins allowed.
    allow_oidc: OIDC logins allowed.
    otp_required: Password logins need a second factor.
    must_change_password: The password is a one-time password.
    check_policy: Apply the password rules; only the CLI's initial admin skips them (a one-time password that
      must be changed at the first sign-in, when the rules apply).
    dav: DAV settings: names of the first calendar and address book; None = the defaults.

  Returns:
    The new user.

  Raises:
    Problem: 409 if the e-mail is taken, 422 if the password is rejected, 403 on escalation.
  """
  roles = await get_roles(session, role_ids)
  if actor is not None:
    ensure_can_grant(actor, (permission for role in roles for permission in role.permissions))
  email = _checked_email(email)
  if await find_user_by_email(session, email) is not None:
    raise Problem(409, 'Conflict', 'a user with this e-mail address exists')

  user = User(
    email=email,
    full_name=full_name.strip(),
    allow_password=allow_password,
    allow_oidc=allow_oidc,
    otp_required=otp_required,
    must_change_password=False,
    role_assignments=[],
  )
  if password is not None:
    await _set_password(user, password, must_change=must_change_password, check_policy=check_policy)
  _set_roles(user, roles)
  session.add(user)
  await session.flush()
  dav = dav or DavSettings()
  await principals.create_for_user(session, user, calendar=dav.default_calendar, addressbook=dav.default_addressbook)
  return user


async def update_user(
  session: AsyncSession,
  actor: Principal,
  user: User,
  *,
  email: str | None = None,
  full_name: str | None = None,
  role_ids: Iterable[uuid.UUID] | None = None,
  allow_password: bool | None = None,
  allow_oidc: bool | None = None,
  otp_required: bool | None = None,
) -> User:
  """Change a user's attributes; `None` leaves a field unchanged.

  Args:
    session: The database session.
    actor: Who changes it.
    user: The user.
    email: New e-mail address.
    full_name: New display name.
    role_ids: New manual role assignments.
    allow_password: Password logins allowed.
    allow_oidc: OIDC logins allowed.
    otp_required: Password logins need a second factor.

  Returns:
    The user.

  Raises:
    Problem: 403 on escalation, 409 for a taken e-mail or the last admin, 422 for an invalid e-mail.
  """
  ensure_can_manage(actor, user)
  if email is not None and (email := _checked_email(email)) != user.email:
    if await find_user_by_email(session, email) is not None:
      raise Problem(409, 'Conflict', 'a user with this e-mail address exists')
    user.email = email
  if full_name is not None:
    user.full_name = full_name.strip()
  if allow_password is not None:
    user.allow_password = allow_password
  if allow_oidc is not None:
    user.allow_oidc = allow_oidc
  if otp_required is not None:
    user.otp_required = otp_required
  if role_ids is not None:
    roles = await get_roles(session, role_ids)
    ensure_can_grant(actor, (permission for role in roles for permission in role.permissions))
    was_admin = GlobalPermission.ADMIN in user.global_permissions
    _set_roles(user, roles)
    if was_admin:
      await _ensure_admin_remains(session)
  await session.flush()
  await principals.sync_user(session, user)
  return user


async def set_status(session: AsyncSession, actor: Principal, user: User, status: UserStatus) -> User:
  """Enable or block a user (blocking ends their sessions).

  Args:
    session: The database session.
    actor: Who changes it.
    user: The user.
    status: The new status.

  Returns:
    The user.

  Raises:
    Problem: 403 on escalation, 409 when blocking oneself or the last admin.
  """
  ensure_can_manage(actor, user)
  if status == UserStatus.BLOCKED:
    if user.id == actor.id:
      raise Problem(409, 'Conflict', 'you cannot block yourself')
    await _ensure_not_last_admin(session, user)
    await sessions.revoke_all(session, user.id)
  user.status = status
  await session.flush()
  return user


async def admin_set_password(
  session: AsyncSession, actor: Principal, user: User, password: str, *, must_change: bool = True, revoke_api_keys: bool = False
) -> User:
  """Set a user's password: by default a one-time password that must be changed at the next login.

  Args:
    session: The database session.
    actor: Who sets it.
    user: The user.
    password: The new password.
    must_change: The user must choose a new password at the next login.
    revoke_api_keys: Also revoke all app passwords: the devices of the user have to be set up again.

  Returns:
    The user.
  """
  ensure_can_manage(actor, user)
  await _set_password(user, password, must_change=must_change)
  await sessions.revoke_all(session, user.id)
  if revoke_api_keys:
    await session.execute(sa.update(ApiKey).where(ApiKey.owner_user_id == user.id, ApiKey.revoked_at.is_(None)).values(revoked_at=utcnow()))
  await session.flush()
  return user


async def change_own_password(session: AsyncSession, user: User, password: str) -> None:
  """A user chooses a new password (the caller has checked the current one).

  Args:
    session: The database session.
    user: The user.
    password: The new password.
  """
  await _set_password(user, password, must_change=False)
  await session.flush()


async def delete_user(session: AsyncSession, actor: Principal, user: User) -> None:
  """Delete a user.

  Args:
    session: The database session.
    actor: Who deletes it.
    user: The user.

  Raises:
    Problem: 403 on escalation, 409 when deleting oneself or the last admin.
  """
  ensure_can_manage(actor, user)
  if user.id == actor.id:
    raise Problem(409, 'Conflict', 'you cannot delete yourself')
  await _ensure_not_last_admin(session, user)
  await session.delete(user)
  await session.flush()


# --- roles -----------------------------------------------------------------------------------------------------------


async def create_role(session: AsyncSession, actor: Principal, *, name: str, description: str, permissions: set[GlobalPermission]) -> Role:
  """Create a custom role.

  Args:
    session: The database session.
    actor: Who creates it.
    name: Unique name.
    description: What it is for.
    permissions: Its permissions.

  Returns:
    The role.

  Raises:
    Problem: 403 on escalation, 409 for a taken name.
  """
  ensure_can_grant(actor, permissions)
  if await session.scalar(sa.select(Role).where(Role.name == name)) is not None:
    raise Problem(409, 'Conflict', 'a role with this name exists')
  role = Role(name=name, description=description, builtin=False, permission_rows=[])
  role.set_permissions(permissions)
  session.add(role)
  await session.flush()
  return role


async def update_role(
  session: AsyncSession,
  actor: Principal,
  role: Role,
  *,
  name: str | None = None,
  description: str | None = None,
  permissions: set[GlobalPermission] | None = None,
) -> Role:
  """Change a role; built-in roles keep their name and permissions.

  Args:
    session: The database session.
    actor: Who changes it.
    role: The role.
    name: New name.
    description: New description.
    permissions: New permissions.

  Returns:
    The role.

  Raises:
    Problem: 403 on escalation, 409 for built-in roles, a taken name or the last admin.
  """
  ensure_can_grant(actor, role.permissions)
  if name is not None and name != role.name:
    if role.builtin:
      raise Problem(409, 'Conflict', 'built-in roles cannot be renamed')
    if await session.scalar(sa.select(Role).where(Role.name == name)) is not None:
      raise Problem(409, 'Conflict', 'a role with this name exists')
    role.name = name
  if description is not None:
    role.description = description
  if permissions is not None and permissions != role.permissions:
    if role.builtin:
      raise Problem(409, 'Conflict', 'the permissions of built-in roles cannot be changed')
    ensure_can_grant(actor, permissions)
    removes_admin = GlobalPermission.ADMIN in role.permissions and GlobalPermission.ADMIN not in permissions
    role.set_permissions(permissions)
    if removes_admin:
      await _ensure_admin_remains(session)
  await session.flush()
  return role


async def delete_role(session: AsyncSession, actor: Principal, role: Role) -> None:
  """Delete a custom role (its assignments go with it).

  Args:
    session: The database session.
    actor: Who deletes it.
    role: The role.

  Raises:
    Problem: 403 on escalation, 409 for built-in roles or the last admin.
  """
  if role.builtin:
    raise Problem(409, 'Conflict', 'built-in roles cannot be deleted')
  ensure_can_grant(actor, role.permissions)
  had_admin = GlobalPermission.ADMIN in role.permissions
  await session.delete(role)
  if had_admin:
    await _ensure_admin_remains(session)
  await session.flush()
