"""WebDAV principals: created together with users, groups, service accounts, rooms and resources."""

import re
import unicodedata
import uuid

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.problems import Problem
from backend.dav.privileges import LEVEL_PRIVILEGES, AccessLevel, Privilege
from backend.db.models import (
  BookingPolicy,
  Collection,
  CollectionKind,
  DavPrincipal,
  DavPrincipalKind,
  Grant,
  GranteeKind,
  Group,
  OutsideHours,
  ServiceAccount,
  User,
)

MAX_NAME_LENGTH = 64
DEFAULT_COLLECTION = 'default'
DEFAULT_COMPONENTS = ('VEVENT', 'VTODO', 'VJOURNAL')


def slugify(text: str) -> str:
  """A URL segment for a name.

  Args:
    text: E.g. the local part of an e-mail address.

  Returns:
    Lower-case ASCII letters, digits, `.`, `_` and `-`.
  """
  plain = unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode().lower()
  return re.sub(r'[^a-z0-9._-]+', '-', plain).strip('-._')[: MAX_NAME_LENGTH - 8] or 'principal'


async def free_name(session: AsyncSession, wanted: str) -> str:
  """A URL segment for a new principal.

  Args:
    session: The database session.
    wanted: E.g. a user name; turned into a valid segment.

  Returns:
    The segment, with a number if it is taken.
  """
  base = slugify(wanted)
  taken = set((await session.scalars(sa.select(DavPrincipal.name).where(DavPrincipal.name.startswith(base, autoescape=True)))).all())
  if base not in taken:
    return base
  return next(name for number in range(2, len(taken) + 3) if (name := f'{base}-{number}') not in taken)


async def _create(session: AsyncSession, principal: DavPrincipal, *, calendar: str, addressbook: str) -> DavPrincipal:
  session.add(principal)
  await session.flush()
  schedules = principal.kind != DavPrincipalKind.GROUP
  if schedules:
    session.add(Collection(owner=principal, kind=CollectionKind.INBOX, name='inbox', display_name='Inbox'))
    session.add(Collection(owner=principal, kind=CollectionKind.OUTBOX, name='outbox', display_name='Outbox'))
    # everyone who signed in may invite and look up free/busy time; the owner can withdraw this
    session.add(Grant(owner_id=principal.id, grantee_kind=GranteeKind.AUTHENTICATED, privileges=int(Privilege.SCHEDULE_DELIVER)))
  if calendar:
    row = Collection(owner=principal, kind=CollectionKind.CALENDAR, name=DEFAULT_COLLECTION, display_name=calendar, components=list(DEFAULT_COMPONENTS))
    session.add(row)
    await session.flush()
    if schedules:
      principal.default_calendar_id = row.id
  if addressbook:
    session.add(Collection(owner=principal, kind=CollectionKind.ADDRESSBOOK, name=DEFAULT_COLLECTION, display_name=addressbook))
  await session.flush()
  return principal


async def create_for_user(session: AsyncSession, user: User, *, calendar: str, addressbook: str) -> DavPrincipal:
  """Create the principal of a new user.

  Args:
    session: The database session.
    user: The user (flushed).
    calendar: Display name of the first calendar; '' = none.
    addressbook: Display name of the first address book; '' = none.

  Returns:
    The principal.
  """
  name = await free_name(session, user.email.partition('@')[0])
  principal = DavPrincipal(name=name, kind=DavPrincipalKind.INDIVIDUAL, display_name=user.full_name, email=user.email, user_id=user.id)
  return await _create(session, principal, calendar=calendar, addressbook=addressbook)


async def create_for_group(session: AsyncSession, group: Group, *, calendar: str = '') -> DavPrincipal:
  """Create the principal of a new group; its members can read and write what the group owns.

  Args:
    session: The database session.
    group: The group (flushed).
    calendar: Display name of the first calendar; '' = none.

  Returns:
    The principal.
  """
  name = await free_name(session, group.name)
  principal = DavPrincipal(name=name, kind=DavPrincipalKind.GROUP, display_name=group.name, description=group.description, group_id=group.id)
  await _create(session, principal, calendar=calendar, addressbook='')
  write = int(LEVEL_PRIVILEGES[AccessLevel.WRITE])
  session.add(Grant(owner_id=principal.id, grantee_kind=GranteeKind.PRINCIPAL, grantee_id=principal.id, privileges=write))
  await session.flush()
  return principal


async def create_for_service_account(session: AsyncSession, account: ServiceAccount) -> DavPrincipal:
  """Create the principal of a new service account, so that collections can be shared with it.

  Args:
    session: The database session.
    account: The service account (flushed).

  Returns:
    The principal.
  """
  name = await free_name(session, account.name)
  principal = DavPrincipal(name=name, kind=DavPrincipalKind.SERVICE, display_name=account.name, service_account_id=account.id)
  return await _create(session, principal, calendar='', addressbook='')


async def _ensure_email_free(session: AsyncSession, email: str, *, except_id: uuid.UUID | None = None) -> None:
  query = sa.select(DavPrincipal.id).where(DavPrincipal.email == email)
  if except_id is not None:
    query = query.where(DavPrincipal.id != except_id)
  if await session.scalar(query) is not None:
    raise Problem(409, 'Conflict', 'this e-mail address is in use')


async def create_resource(
  session: AsyncSession,
  *,
  kind: DavPrincipalKind,
  name: str,
  display_name: str,
  description: str,
  email: str,
  booking_policy: BookingPolicy,
  outside_hours: OutsideHours = OutsideHours.ASK,
  calendar: bool = True,
) -> DavPrincipal:
  """Create a room or a resource with a calendar for its bookings.

  Args:
    session: The database session.
    kind: Room or resource.
    name: URL segment.
    display_name: Display name.
    description: What it is.
    email: Address used to invite it.
    booking_policy: How invitations are answered.
    outside_hours: With `accept-free`, the answer outside its hours.
    calendar: Create its calendar; False if the caller does.

  Returns:
    The principal.

  Raises:
    Problem: 409 for a taken name or address, 422 for another kind.
  """
  if kind not in {DavPrincipalKind.ROOM, DavPrincipalKind.RESOURCE}:
    raise Problem(422, 'Validation failed', 'only rooms and resources are created here')
  if await session.scalar(sa.select(DavPrincipal.id).where(DavPrincipal.name == name)) is not None:
    raise Problem(409, 'Conflict', 'this name is in use')
  await _ensure_email_free(session, email)
  principal = DavPrincipal(
    name=name, kind=kind, display_name=display_name, description=description, email=email, booking_policy=booking_policy, outside_hours=outside_hours
  )
  return await _create(session, principal, calendar=display_name if calendar else '', addressbook='')


async def update_resource(
  session: AsyncSession,
  principal: DavPrincipal,
  *,
  display_name: str | None = None,
  description: str | None = None,
  email: str | None = None,
  booking_policy: BookingPolicy | None = None,
  outside_hours: OutsideHours | None = None,
) -> DavPrincipal:
  """Change a principal; `None` leaves a field unchanged.

  Args:
    session: The database session.
    principal: The principal.
    display_name: New display name.
    description: New description.
    email: New address.
    booking_policy: New policy.
    outside_hours: New answer outside its hours.

  Returns:
    The principal.
  """
  if email is not None and email != principal.email:
    await _ensure_email_free(session, email, except_id=principal.id)
    principal.email = email
  if display_name is not None:
    principal.display_name = display_name
  if description is not None:
    principal.description = description
  if booking_policy is not None:
    principal.booking_policy = booking_policy
  if outside_hours is not None:
    principal.outside_hours = outside_hours
  await session.flush()
  return principal


async def by_name(session: AsyncSession, name: str) -> DavPrincipal | None:
  """Look a principal up by its URL segment.

  Args:
    session: The database session.
    name: The segment.

  Returns:
    The principal, if any.
  """
  return await session.scalar(sa.select(DavPrincipal).where(DavPrincipal.name == name))


async def by_address(session: AsyncSession, address: str) -> DavPrincipal | None:
  """Look a principal up by calendar user address.

  Args:
    session: The database session.
    address: E.g. `mailto:alice@example.org`.

  Returns:
    The principal, if it is local.
  """
  scheme, _, value = address.strip().partition(':')
  if scheme.lower() != 'mailto' or not value:
    return None
  return await session.scalar(sa.select(DavPrincipal).where(DavPrincipal.email == value.strip().lower()))


async def get(session: AsyncSession, principal_id: uuid.UUID) -> DavPrincipal:
  """Load a principal.

  Args:
    session: The database session.
    principal_id: Its id.

  Returns:
    The principal.

  Raises:
    Problem: 404 if it does not exist.
  """
  principal = await session.get(DavPrincipal, principal_id)
  if principal is None:
    raise Problem(404, 'Principal not found')
  return principal


async def of_user(session: AsyncSession, user_id: uuid.UUID) -> DavPrincipal | None:
  """The principal of a user.

  Args:
    session: The database session.
    user_id: The user.

  Returns:
    The principal.
  """
  return await session.scalar(sa.select(DavPrincipal).where(DavPrincipal.user_id == user_id))


async def of_service_account(session: AsyncSession, account_id: uuid.UUID) -> DavPrincipal | None:
  """The principal of a service account.

  Args:
    session: The database session.
    account_id: The service account.

  Returns:
    The principal.
  """
  return await session.scalar(sa.select(DavPrincipal).where(DavPrincipal.service_account_id == account_id))


async def sync_user(session: AsyncSession, user: User) -> None:
  """Follow a changed name or e-mail address of a user.

  Args:
    session: The database session.
    user: The user.
  """
  principal = await of_user(session, user.id)
  if principal is None:
    return
  if principal.email != user.email:
    await _ensure_email_free(session, user.email, except_id=principal.id)
    principal.email = user.email
  principal.display_name = user.full_name
  await session.flush()


async def sync_group(session: AsyncSession, group: Group) -> None:
  """Follow a changed name or description of a group.

  Args:
    session: The database session.
    group: The group.
  """
  principal = await session.scalar(sa.select(DavPrincipal).where(DavPrincipal.group_id == group.id))
  if principal is not None:
    principal.display_name = group.name
    principal.description = group.description
    await session.flush()
