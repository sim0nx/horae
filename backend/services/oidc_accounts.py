"""Turning a validated OIDC identity into a local user: linking, provisioning and role mapping."""

import logging
import uuid

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.problems import Problem
from backend.auth.oidc import OidcClaims, OidcError
from backend.auth.permissions import GlobalPermission
from backend.auth.principal import Principal
from backend.db.base import utcnow
from backend.db.models import LinkedVia, OidcIdentity, OidcRoleMapping, RoleSource, User, UserRole, UserStatus
from backend.services import principals
from backend.services import users as user_service
from backend.settings import DavSettings, OidcSettings

logger = logging.getLogger(__name__)


async def _identity(session: AsyncSession, claims: OidcClaims) -> OidcIdentity | None:
  return await session.scalar(sa.select(OidcIdentity).where(OidcIdentity.issuer == claims.issuer, OidcIdentity.subject == claims.subject))


async def belongs_to(session: AsyncSession, claims: OidcClaims, user_id: uuid.UUID | None) -> bool:
  """Whether a provider account is linked to a certain user.

  Args:
    session: The database session.
    claims: The validated claims.
    user_id: The user.

  Returns:
    True if it is.
  """
  identity = await _identity(session, claims)
  return identity is not None and identity.user_id == user_id


async def resolve_login(session: AsyncSession, claims: OidcClaims, settings: OidcSettings, dav: DavSettings | None = None) -> User:
  """Find, link or create the user of an OIDC login, then apply the role mapping.

  Args:
    session: The database session.
    claims: The validated claims.
    settings: OIDC settings.
    dav: DAV settings: names of the first calendar and address book; None = the defaults.

  Returns:
    The user (active).

  Raises:
    OidcError: With a user-facing code when the login cannot proceed.
  """
  identity = await _identity(session, claims)
  if identity is not None:
    user = await session.get(User, identity.user_id)
    if user is None:
      raise OidcError('account_missing', 'identity without user')
  else:
    user = await _link_or_create(session, claims, settings, dav or DavSettings())
    identity = await _identity(session, claims)

  if not user.allow_oidc:
    raise OidcError('oidc_not_allowed', f'user {user.email} may not use single sign-on')
  await sync_roles(session, user, claims.groups)
  if user.status != UserStatus.ACTIVE:
    raise OidcError('account_pending', f'user {user.email} is blocked or awaiting approval')
  if identity is not None:
    identity.last_login_at = utcnow()
  await session.flush()
  return user


async def _link_or_create(session: AsyncSession, claims: OidcClaims, settings: OidcSettings, dav: DavSettings) -> User:
  existing = await user_service.find_user_by_email(session, claims.email) if claims.email is not None else None
  if existing is not None:
    if not (settings.link_verified_email and claims.email_verified):
      raise OidcError('email_in_use', f'{claims.email} belongs to a local account that is not linked to this provider')
    if not existing.allow_oidc:
      raise OidcError('oidc_not_allowed', f'user {existing.email} may not use single sign-on')
    logger.warning('auto-linking OIDC subject %s of %s to existing user %s by verified e-mail', claims.subject, claims.issuer, existing.email)
    session.add(OidcIdentity(user_id=existing.id, issuer=claims.issuer, subject=claims.subject, linked_via=LinkedVia.EMAIL))
    await session.flush()
    return existing

  if claims.email is None:
    raise OidcError('email_missing', 'the provider did not send an e-mail address')
  try:
    email = user_service.validate_email(claims.email)  # the same rule as for users created in the UI or CLI
  except ValueError as exc:
    raise OidcError('email_invalid', f'the provider sent an unusable e-mail address: {exc}') from exc
  user = User(
    email=email,
    full_name=claims.name or claims.email.split('@')[0],
    password_hash=None,
    status=UserStatus.ACTIVE if settings.auto_activate else UserStatus.BLOCKED,
    allow_password=False,
    allow_oidc=True,
    role_assignments=[],
  )
  session.add(user)
  await session.flush()
  await principals.create_for_user(session, user, calendar=dav.default_calendar, addressbook=dav.default_addressbook)
  session.add(OidcIdentity(user_id=user.id, issuer=claims.issuer, subject=claims.subject, linked_via=LinkedVia.LOGIN))
  await session.flush()
  logger.info('created user %s from OIDC login (%s)', user.email, user.status.value)
  return user


async def sync_roles(session: AsyncSession, user: User, groups: list[str]) -> None:
  """Replace the user's OIDC-sourced roles with those mapped from `groups`; manual roles are untouched.

  The last active admin never loses `admin` through a mapping change (the old OIDC roles are kept and a warning logged).

  Args:
    session: The database session.
    user: The user.
    groups: Values of the roles claim.
  """
  values = [value for value in groups if '\x00' not in value]  # PostgreSQL rejects NUL in text parameters
  mappings = (await session.scalars(sa.select(OidcRoleMapping).where(OidcRoleMapping.claim_value.in_(values)))).all()
  wanted = {mapping.role_id: mapping.role for mapping in mappings}
  current = {assignment.role_id: assignment for assignment in user.role_assignments if assignment.source == RoleSource.OIDC}
  manual = {assignment.role_id for assignment in user.role_assignments if assignment.source == RoleSource.MANUAL}
  if set(current) == set(wanted) - manual:
    return

  was_admin = GlobalPermission.ADMIN in user.global_permissions
  snapshot = [assignment.role for assignment in current.values()]
  for role_id, assignment in current.items():
    if role_id not in wanted:
      user.role_assignments.remove(assignment)
  for role_id, role in wanted.items():
    if role_id not in current and role_id not in manual:
      user.role_assignments.append(UserRole(role_id=role.id, role=role, source=RoleSource.OIDC))
  await session.flush()

  if was_admin and user.status == UserStatus.ACTIVE and await user_service.active_admin_count(session) == 0:
    logger.warning('OIDC role mapping would remove the last active admin (%s); keeping the previous roles', user.email)
    for assignment in list(user.role_assignments):
      if assignment.source == RoleSource.OIDC:
        user.role_assignments.remove(assignment)
    await session.flush()
    for role in snapshot:
      user.role_assignments.append(UserRole(role_id=role.id, role=role, source=RoleSource.OIDC))
    await session.flush()


async def link_identity(session: AsyncSession, user: User, claims: OidcClaims) -> None:
  """Connect a provider account to the logged-in user ("connect single sign-on").

  Args:
    session: The database session.
    user: The logged-in user.
    claims: The validated claims.

  Raises:
    OidcError: If the provider account already belongs to another user.
  """
  identity = await _identity(session, claims)
  if identity is not None:
    if identity.user_id != user.id:
      raise OidcError('identity_in_use', 'this provider account is linked to another user')
    return
  session.add(OidcIdentity(user_id=user.id, issuer=claims.issuer, subject=claims.subject, linked_via=LinkedVia.SELF))
  await session.flush()


async def identities(session: AsyncSession, user_id: uuid.UUID) -> list[OidcIdentity]:
  """OIDC identities of a user.

  Args:
    session: The database session.
    user_id: The user.

  Returns:
    The identities, oldest first.
  """
  query = sa.select(OidcIdentity).where(OidcIdentity.user_id == user_id).order_by(OidcIdentity.created_at, OidcIdentity.id)
  return list((await session.scalars(query)).all())


async def unlink(session: AsyncSession, actor: Principal, user: User, identity_id: uuid.UUID) -> None:
  """Remove an OIDC identity (self-service or by a user manager); keeps at least one way to log in.

  Args:
    session: The database session.
    actor: Who removes it.
    user: The user.
    identity_id: The identity.

  Raises:
    Problem: 403 on escalation, 404 for an unknown identity, 409 if it is the only way to log in.
  """
  if actor.id != user.id:
    user_service.ensure_can_manage(actor, user)
  identity = await session.get(OidcIdentity, identity_id)
  if identity is None or identity.user_id != user.id:
    raise Problem(404, 'Identity not found')
  # a stored password counts as a way to log in only when it can be used to log in
  if (user.password_hash is None or not user.allow_password) and len(await identities(session, user.id)) == 1:
    raise Problem(409, 'Conflict', 'this is the only way the user can log in')
  await session.delete(identity)
  await session.flush()


# --- role mappings ---------------------------------------------------------------------------------------------------


async def list_mappings(session: AsyncSession) -> list[OidcRoleMapping]:
  """All claim -> role mappings.

  Args:
    session: The database session.

  Returns:
    The mappings, ordered by claim value.
  """
  return list((await session.scalars(sa.select(OidcRoleMapping).order_by(OidcRoleMapping.claim_value, OidcRoleMapping.id))).all())


async def create_mapping(session: AsyncSession, actor: Principal, claim_value: str, role_id: uuid.UUID) -> OidcRoleMapping:
  """Map a claim value to a role (only roles whose permissions the actor holds).

  Args:
    session: The database session.
    actor: Who creates it.
    claim_value: Value of the roles claim.
    role_id: The role.

  Returns:
    The mapping.

  Raises:
    Problem: 403 on escalation, 404 for an unknown role, 409 if it exists.
  """
  role = await user_service.get_role(session, role_id)
  user_service.ensure_can_grant(actor, role.permissions)
  query = sa.select(OidcRoleMapping).where(OidcRoleMapping.claim_value == claim_value, OidcRoleMapping.role_id == role_id)
  if await session.scalar(query) is not None:
    raise Problem(409, 'Conflict', 'this mapping exists')
  mapping = OidcRoleMapping(claim_value=claim_value, role_id=role.id, role=role)
  session.add(mapping)
  await session.flush()
  return mapping


async def delete_mapping(session: AsyncSession, actor: Principal, mapping_id: uuid.UUID) -> None:
  """Remove a mapping; affected users lose the role at their next OIDC login.

  Args:
    session: The database session.
    actor: Who removes it.
    mapping_id: The mapping.

  Raises:
    Problem: 403 on escalation, 404 for an unknown mapping.
  """
  mapping = await session.get(OidcRoleMapping, mapping_id)
  if mapping is None:
    raise Problem(404, 'Mapping not found')
  user_service.ensure_can_grant(actor, mapping.role.permissions)
  await session.delete(mapping)
  await session.flush()
