"""Calendars and address books: creating, changing, sharing, binding into homes and secret links."""

import re
import uuid
from collections.abc import Iterable

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.dav.errors import DavError, calendar_condition
from backend.dav.privileges import Privilege
from backend.dav.xml import cal, dav
from backend.db.models import Binding, Collection, CollectionKind, DavPrincipal, Grant, GranteeKind
from backend.ical import calendar as ical
from backend.services import compute
from backend.services.principals import DEFAULT_COMPONENTS
from backend.settings import DavSettings

SCHEDULING_KINDS = frozenset({CollectionKind.INBOX, CollectionKind.OUTBOX})
RESERVED_NAMES = frozenset({'inbox', 'outbox'})
MAX_NAME_LENGTH = 200
MAX_TIMEZONE_LENGTH = 64 * 1024
_COLOR = re.compile(r'^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$')


def check_name(name: str) -> str:
  """Check a URL segment.

  Args:
    name: The decoded segment.

  Returns:
    The name.

  Raises:
    DavError: 403 if it cannot be used.
  """
  if not 0 < len(name) <= MAX_NAME_LENGTH or '/' in name or name in {'.', '..'} or any(ord(char) < 0x20 or ord(char) == 0x7F for char in name):
    raise DavError(403, 'this name cannot be used')
  return name


def check_color(value: str | None) -> str | None:
  """Check a colour; Apple clients add an alpha channel, which is kept.

  Args:
    value: `#RRGGBB`, `#RRGGBBAA` or nothing.

  Returns:
    The colour, None if empty.

  Raises:
    DavError: 409 for another format.
  """
  if value is None or not value.strip():
    return None
  if not _COLOR.match(value.strip()):
    raise DavError(409, 'a colour is written #RRGGBB')
  return value.strip()


def check_components(components: Iterable[str]) -> list[str]:
  """Check the component types of a new calendar.

  Args:
    components: Upper-case names; empty = the defaults.

  Returns:
    The component types.

  Raises:
    DavError: 403 for a type the server does not store.
  """
  wanted = list(dict.fromkeys(components)) or list(DEFAULT_COMPONENTS)
  unknown = [name for name in wanted if name not in ical.ALL_COMPONENTS]
  if unknown:
    raise calendar_condition('supported-calendar-component', f'{unknown[0]} is not supported')
  return wanted


async def name_taken(session: AsyncSession, principal: DavPrincipal, kind: CollectionKind, name: str) -> bool:
  """Whether a URL segment is used in a home (by an own collection or a binding).

  Args:
    session: The database session.
    principal: Whose home.
    kind: Calendar or address book.
    name: The segment.

  Returns:
    True if it is taken.
  """
  if kind == CollectionKind.CALENDAR and name in RESERVED_NAMES:
    return True
  own = sa.select(Collection.id).where(Collection.owner_id == principal.id, Collection.kind == kind, Collection.name == name)
  bound = sa.select(Binding.id).where(Binding.principal_id == principal.id, Binding.kind == kind, Binding.name == name)
  return await session.scalar(own) is not None or await session.scalar(bound) is not None


async def create(
  session: AsyncSession,
  owner: DavPrincipal,
  kind: CollectionKind,
  *,
  name: str | None = None,
  display_name: str = '',
  description: str = '',
  color: str | None = None,
  components: Iterable[str] = (),
  timezone: str | None = None,
  transparent: bool = False,
) -> Collection:
  """Create a calendar or an address book.

  Args:
    session: The database session.
    owner: The owner.
    kind: Calendar or address book.
    name: URL segment; None = generated.
    display_name: Display name.
    description: Description.
    color: Colour.
    components: Allowed component types of a calendar.
    timezone: Timezone of a calendar (iCalendar object).
    transparent: The calendar does not count for free/busy.

  Returns:
    The collection.

  Raises:
    DavError: 405 if the URL is in use.
  """
  name = check_name(name) if name is not None else str(uuid.uuid4())
  if await name_taken(session, owner, kind, name):
    raise DavError(405, 'this URL is in use', dav('resource-must-be-null'))
  collection = Collection(
    owner=owner,
    kind=kind,
    name=name,
    display_name=display_name.strip()[:200] or name[:200],
    description=description,
    color=check_color(color),
    components=check_components(components) if kind == CollectionKind.CALENDAR else [],
    timezone=timezone,
    transparent=transparent,
  )
  session.add(collection)
  await session.flush()
  if kind == CollectionKind.CALENDAR and owner.default_calendar_id is None and owner.group_id is None and 'VEVENT' in collection.components:
    owner.default_calendar_id = collection.id
    await session.flush()
  return collection


def receives_invitations(collection: Collection) -> bool:
  """Whether invitations to the owner are stored here. Groups get none, so all of their calendars can be deleted.

  Args:
    collection: The collection.

  Returns:
    True for the default calendar of everybody but groups.
  """
  return collection.owner.group_id is None and collection.owner.default_calendar_id == collection.id


async def delete(session: AsyncSession, collection: Collection) -> None:
  """Delete a calendar or address book with everything in it.

  Args:
    session: The database session.
    collection: The collection.

  Raises:
    DavError: 403 for scheduling collections and the calendar that receives invitations (RFC 6638 §4.3).
  """
  if collection.kind in SCHEDULING_KINDS:
    raise DavError(403, 'scheduling collections cannot be deleted')
  if receives_invitations(collection):
    raise calendar_condition('default-calendar-needed', 'invitations are stored in this calendar; choose another default calendar first')
  await session.delete(collection)
  await session.flush()


async def get(session: AsyncSession, collection_id: uuid.UUID) -> Collection:
  """Load a collection.

  Args:
    session: The database session.
    collection_id: Its id.

  Returns:
    The collection.

  Raises:
    DavError: 404 if it does not exist.
  """
  collection = await session.get(Collection, collection_id)
  if collection is None:
    raise DavError(404, 'collection not found')
  return collection


async def owned(session: AsyncSession, owner: DavPrincipal, *kinds: CollectionKind) -> list[Collection]:
  """Collections of a principal.

  Args:
    session: The database session.
    owner: The owner.
    *kinds: Only these kinds.

  Returns:
    The collections, in display order.
  """
  query = sa.select(Collection).where(Collection.owner_id == owner.id, Collection.kind.in_(kinds))
  return list((await session.scalars(query.order_by(Collection.sort_order, Collection.created_at, Collection.id))).all())


async def scheduling_collection(session: AsyncSession, owner: DavPrincipal, kind: CollectionKind) -> Collection | None:
  """The inbox or outbox of a principal.

  Args:
    session: The database session.
    owner: The principal.
    kind: Inbox or outbox.

  Returns:
    The collection, if the principal takes part in scheduling.
  """
  return await session.scalar(sa.select(Collection).where(Collection.owner_id == owner.id, Collection.kind == kind))


async def default_calendar(session: AsyncSession, owner: DavPrincipal) -> Collection | None:
  """Where invitations for a principal are stored.

  Args:
    session: The database session.
    owner: The principal.

  Returns:
    The chosen calendar, else the oldest one for events, if any.
  """
  if owner.default_calendar_id is not None:
    chosen = await session.get(Collection, owner.default_calendar_id)
    if chosen is not None and chosen.owner_id == owner.id:
      return chosen
  return next((row for row in await owned(session, owner, CollectionKind.CALENDAR) if 'VEVENT' in row.components), None)


# --- bindings (RFC 5842) ------------------------------------------------------------------------------------------------


async def bindings_of(session: AsyncSession, principal: DavPrincipal, kind: CollectionKind | None = None) -> list[Binding]:
  """Shared collections shown in a principal's homes.

  Args:
    session: The database session.
    principal: The principal.
    kind: Only this home.

  Returns:
    The bindings.
  """
  query = sa.select(Binding).where(Binding.principal_id == principal.id).order_by(Binding.created_at, Binding.id)
  if kind is not None:
    query = query.where(Binding.kind == kind)
  return list((await session.scalars(query)).all())


async def bind(session: AsyncSession, principal: DavPrincipal, collection: Collection, name: str | None = None) -> Binding:
  """Show a collection of someone else in a principal's home (idempotent).

  Args:
    session: The database session.
    principal: In whose home.
    collection: The collection.
    name: URL segment; None = generated.

  Returns:
    The binding.

  Raises:
    DavError: 403 for own or scheduling collections, 409 for a taken URL.
  """
  if collection.owner_id == principal.id or collection.kind in SCHEDULING_KINDS:
    raise DavError(403, 'only collections of other principals can be bound', dav('binding-allowed'))
  existing = await session.scalar(sa.select(Binding).where(Binding.principal_id == principal.id, Binding.collection_id == collection.id))
  if existing is not None:
    return existing
  name = check_name(name) if name is not None else f'shared-{collection.id}'
  if await name_taken(session, principal, collection.kind, name):
    raise DavError(409, 'this URL is in use', dav('can-overwrite'))
  binding = Binding(principal_id=principal.id, kind=collection.kind, name=name, collection=collection)
  session.add(binding)
  await session.flush()
  return binding


# --- grants -------------------------------------------------------------------------------------------------------------


async def grants_on(session: AsyncSession, scope: Collection | DavPrincipal) -> list[Grant]:
  """Grants on a collection, or on everything a principal owns.

  Args:
    session: The database session.
    scope: The collection or the owner.

  Returns:
    The grants.
  """
  condition = Grant.collection_id == scope.id if isinstance(scope, Collection) else Grant.owner_id == scope.id
  return list((await session.scalars(sa.select(Grant).where(condition).order_by(Grant.created_at, Grant.id))).all())


async def set_grant(
  session: AsyncSession, scope: Collection | DavPrincipal, grantee_kind: GranteeKind, grantee: DavPrincipal | None, privileges: Privilege
) -> Grant | None:
  """Set what a grantee may do; replaces an earlier grant for the same grantee.

  Args:
    session: The database session.
    scope: The collection or the owner of the collections.
    grantee_kind: Whom the grant is for.
    grantee: The principal of a `principal` grant.
    privileges: The privileges; none removes the grant.

  Returns:
    The grant, None if it was removed.
  """
  grantee_id = grantee.id if grantee is not None else None
  rows = [row for row in await grants_on(session, scope) if row.grantee_kind == grantee_kind and row.grantee_id == grantee_id]
  row = next(iter(rows), None)
  if not privileges:
    if row is not None:
      await session.delete(row)
      await session.flush()
    return None
  if row is None:
    row = Grant(grantee_kind=grantee_kind, grantee=grantee, privileges=0)
    if isinstance(scope, Collection):
      row.collection_id = scope.id
    else:
      row.owner_id = scope.id
    session.add(row)
  row.privileges = int(privileges)
  await session.flush()
  return row


async def check_availability(text: str, settings: DavSettings) -> str | None:
  """Check a `CALDAV:calendar-availability` value (RFC 7953 §7.2.4).

  Args:
    text: An iCalendar object with one VAVAILABILITY and its timezones; '' removes it.
    settings: DAV settings (size of an object).

  Returns:
    The object, with the definitions of well-known timezones it uses; None to remove it.

  Raises:
    DavError: 403 unless it is a valid VAVAILABILITY and nothing else.
  """
  text = text.strip()
  if not text:
    return None
  if len(text.encode()) > settings.max_resource_kb * 1024:
    raise DavError(403, 'the availability is too large', cal('max-resource-size'))
  completed = ical.with_timezones(text)
  try:
    found = await compute.run(ical.validate, completed)
  except ical.InvalidCalendarError as exc:
    raise DavError(403, str(exc), cal('valid-calendar-data')) from exc
  if found.component != 'VAVAILABILITY':
    raise DavError(403, 'expected one VAVAILABILITY', cal('valid-calendar-data'))
  return completed


def check_timezone(text: str) -> str | None:
  """Check a `CALDAV:calendar-timezone` value.

  Args:
    text: An iCalendar object; '' removes the timezone.

  Returns:
    The object.

  Raises:
    DavError: 403 unless it holds exactly one VTIMEZONE.
  """
  if not text.strip():
    return None
  if len(text) > MAX_TIMEZONE_LENGTH:
    raise DavError(403, 'the timezone is too long', cal('valid-calendar-data'))
  try:
    tree = ical.parse_tree(text.strip())
    ical.check_zones(tree)
  except ical.InvalidCalendarError as exc:
    raise DavError(403, str(exc), cal('valid-calendar-data')) from exc
  if [item.name for item in tree.children] != ['VTIMEZONE']:
    raise DavError(403, 'expected exactly one VTIMEZONE', cal('valid-calendar-data'))
  return text.strip()
