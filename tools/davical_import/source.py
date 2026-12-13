"""Reads a DAViCal database. The connection is read-only, and every query sees the same state of the data."""

import contextlib
import dataclasses
import enum
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any

import sqlalchemy as sa
import sqlalchemy.exc
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from backend.dav.privileges import Privilege
from backend.db.engine import async_url
from tools.davical_import.access import privileges_of

MINIMUM_REVISION = (1, 2, 11)


class SourceError(Exception):
  """The database cannot be read as a DAViCal database."""


class Kind(enum.IntEnum):
  """`principal_type` of DAViCal.

  Attributes:
    PERSON: A user.
    RESOURCE: A resource.
    GROUP: A group.
    ROOM: A room (since database revision 1.3.6).
  """

  PERSON = 1
  RESOURCE = 2
  GROUP = 3
  ROOM = 4


@dataclasses.dataclass(slots=True)
class SourcePrincipal:
  """A principal with its `usr` row.

  Attributes:
    id: Principal id.
    kind: What it is.
    username: Login name and first segment of its URLs.
    name: Display name.
    email: E-mail address, possibly empty.
    active: It can sign in.
    admin: It has the role Admin.
    default: Privileges of everybody on everything it owns.
    grants: Privileges by grantee on everything it owns.
    default_calendar: URL of the calendar for invitations, if one was chosen.
  """

  id: int
  kind: Kind
  username: str
  name: str
  email: str
  active: bool
  admin: bool
  default: Privilege
  grants: dict[int, Privilege] = dataclasses.field(default_factory=dict)
  default_calendar: str = ''


@dataclasses.dataclass(slots=True)
class SourceCollection:
  """A collection.

  Attributes:
    id: Its id.
    owner: Principal id of the owner.
    path: `/<username>/<name>/`.
    name: Display name.
    description: Description.
    calendar: It is a calendar.
    addressbook: It is an address book.
    default: Privileges of everybody; None = those of the owner apply.
    transparent: It does not count for free/busy.
    tzid: Its timezone.
    public: It could be read without an account.
    grants: Privileges by grantee.
    properties: Properties clients stored, by name.
  """

  id: int
  owner: int
  path: str
  name: str
  description: str
  calendar: bool
  addressbook: bool
  default: Privilege | None
  transparent: bool
  tzid: str
  public: bool
  grants: dict[int, Privilege] = dataclasses.field(default_factory=dict)
  properties: dict[str, str] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass(frozen=True, slots=True)
class SourceBinding:
  """A collection of somebody else shown in a home.

  Attributes:
    principal: In whose home.
    collection: The collection; None for an external one.
    path: `/<username>/<name>/`.
    name: Own display name.
    ticket: What a ticket used for the binding allows; None without one.
  """

  principal: int
  collection: int | None
  path: str
  name: str
  ticket: Privilege | None


@dataclasses.dataclass(frozen=True, slots=True)
class SourceItem:
  """An event, task, journal entry or contact.

  Attributes:
    path: Its URL path.
    data: iCalendar or vCard.
    kind: E.g. `VEVENT`.
    modified: When it was last changed.
  """

  path: str
  data: str
  kind: str
  modified: Any


@dataclasses.dataclass(slots=True)
class Source:
  """Everything but the objects themselves.

  Attributes:
    revision: Database revision.
    principals: By id.
    members: Direct members (principal ids) by group.
    collections: By id, in the order they were created.
    bindings: Collections of others shown in homes.
    timezones: IANA name by `tzid`.
    tickets: Number of tickets (secret links), including those for free/busy.
  """

  revision: tuple[int, int, int]
  principals: dict[int, SourcePrincipal]
  members: dict[int, set[int]]
  collections: dict[int, SourceCollection]
  bindings: list[SourceBinding]
  timezones: dict[str, str]
  tickets: int


def _bits(value: object) -> int:
  return int(str(value), 2) if value else 0


async def _rows(connection: AsyncConnection, table: str, *, without: str = '', order: str = '') -> list[dict[str, Any]]:
  # whole rows as JSON: columns that only some versions of DAViCal have are simply missing
  row = f"to_jsonb(t) - '{without}'" if without else 'to_jsonb(t)'
  query = f'SELECT {row} FROM {table} t' + (f' ORDER BY {order}' if order else '')  # noqa: S608  # constants of this module
  return [dict(item) for item in (await connection.scalars(sa.text(query))).all()]


class DavicalDatabase:
  """An open DAViCal database.

  Args:
    connection: The connection, in a read-only transaction.
  """

  def __init__(self, connection: AsyncConnection) -> None:
    self._connection = connection

  async def _revision(self) -> tuple[int, int, int]:
    found = await self._connection.scalar(sa.text("SELECT to_regclass('awl_db_revision') IS NOT NULL AND to_regclass('caldav_data') IS NOT NULL"))
    if not found:
      raise SourceError('this is not a DAViCal database')
    rows = await _rows(self._connection, 'awl_db_revision')
    revision = max(((int(row['schema_major']), int(row['schema_minor']), int(row['schema_patch'])) for row in rows), default=(0, 0, 0))
    if revision < MINIMUM_REVISION:
      wanted = '.'.join(map(str, MINIMUM_REVISION))
      raise SourceError(f'the database has revision {".".join(map(str, revision))}; run update-davical-database first (at least {wanted})')
    return revision

  async def read(self) -> Source:
    """Read everything but the objects.

    Returns:
      The data.

    Raises:
      SourceError: If this is not a DAViCal database, or one that is too old.
    """
    connection = self._connection
    revision = await self._revision()
    users = {row['user_no']: row for row in await _rows(connection, 'usr', without='password')}
    admins = set((await connection.scalars(sa.text("SELECT user_no FROM role_member JOIN roles USING (role_no) WHERE role_name = 'Admin'"))).all())
    principals: dict[int, SourcePrincipal] = {}
    by_user: dict[int, int] = {}
    for row in await _rows(connection, 'principal', order='principal_id'):
      user = users.get(row['user_no'])
      if user is None:
        continue
      by_user[row['user_no']] = row['principal_id']
      principals[row['principal_id']] = SourcePrincipal(
        id=row['principal_id'],
        kind=Kind(row['type_id']),
        username=user['username'],
        name=row['displayname'] or user['fullname'] or user['username'],
        email=(user['email'] or '').strip(),
        active=bool(user['active']),
        admin=row['user_no'] in admins,
        default=privileges_of(_bits(row['default_privileges'])),
      )

    collections = {
      row['collection_id']: SourceCollection(
        id=row['collection_id'],
        owner=by_user[row['user_no']],
        path=row['dav_name'],
        name=row['dav_displayname'] or '',
        description=row.get('description') or '',
        calendar=bool(row['is_calendar']),
        addressbook=bool(row['is_addressbook']),
        default=privileges_of(_bits(row['default_privileges'])) if row['default_privileges'] is not None else None,
        transparent=row['schedule_transp'] == 'transparent',
        tzid=row['timezone'] or '',
        public=bool(row['publicly_readable'] or row['public_events_only']),
      )
      for row in await _rows(connection, 'collection', order='created, collection_id')
      if row['user_no'] in by_user
    }
    for row in await _rows(connection, 'grants'):
      scope = collections.get(row['by_collection']) if row['by_collection'] is not None else principals.get(row['by_principal'])
      if scope is not None and row['to_principal'] in principals:
        scope.grants[row['to_principal']] = privileges_of(_bits(row['privileges']))
    await self._properties(principals, collections)

    members: dict[int, set[int]] = {}
    for row in await _rows(connection, 'group_member'):
      members.setdefault(row['group_id'], set()).add(row['member_id'])
    tickets = {row['ticket_id']: privileges_of(_bits(row['privileges'])) for row in await _rows(connection, 'access_ticket')}
    valid = set((await connection.scalars(sa.text('SELECT ticket_id FROM access_ticket WHERE expires IS NULL OR expires > now()'))).all())
    bindings = [
      SourceBinding(
        principal=row['dav_owner_id'],
        collection=row['bound_source_id'],
        path=row['dav_name'],
        name=row['dav_displayname'] or '',
        ticket=tickets[row['access_ticket_id']] if row['access_ticket_id'] in valid else None,
      )
      for row in await _rows(connection, 'dav_binding', order='bind_id')
    ]
    timezones = {row['tzid']: row['olson_name'] or row['tzid'] for row in await _rows(connection, 'timezones')}
    free_busy_tickets = int(await connection.scalar(sa.text('SELECT count(*) FROM freebusy_ticket')) or 0)
    return Source(revision, principals, members, collections, bindings, timezones, len(tickets) + free_busy_tickets)

  async def _properties(self, principals: dict[int, SourcePrincipal], collections: dict[int, SourceCollection]) -> None:
    by_path = {item.path: item for item in collections.values()}
    homes = {f'/{item.username}/': item for item in principals.values()}
    for row in await _rows(self._connection, 'property'):
      name, value = row['property_name'], row['property_value'] or ''
      if (collection := by_path.get(row['dav_name'])) is not None:
        collection.properties[name] = value
      elif (principal := homes.get(row['dav_name'])) is not None and name.endswith(':schedule-default-calendar-URL'):
        principal.default_calendar = value

  async def items(self, collection: SourceCollection) -> AsyncIterator[SourceItem]:
    """The objects of a collection, one after the other.

    Args:
      collection: The collection.

    Yields:
      The objects, oldest first.
    """
    query = 'SELECT dav_name, caldav_data, caldav_type, modified FROM caldav_data WHERE collection_id = :id ORDER BY created, dav_id'
    async with self._connection.stream(sa.text(query), {'id': collection.id}) as result:
      async for path, data, kind, modified in result:
        yield SourceItem(path, data or '', (kind or '').upper(), modified)


@contextlib.asynccontextmanager
async def open_database(url: str) -> AsyncGenerator[DavicalDatabase]:
  """Open a DAViCal database.

  Args:
    url: `postgresql://user:password@host/davical`; without a password the usual ways of PostgreSQL apply (`~/.pgpass`).

  Yields:
    The database.

  Raises:
    SourceError: If it cannot be reached or is not PostgreSQL.
  """
  try:
    parsed = async_url(url)
  except (ValueError, sqlalchemy.exc.ArgumentError) as exc:
    raise SourceError(f'invalid address: {exc}') from exc
  if parsed.get_backend_name() != 'postgresql':
    raise SourceError('DAViCal uses PostgreSQL: postgresql://user@host/davical')
  engine = create_async_engine(parsed)
  try:
    try:
      connection = await engine.connect()
    except sqlalchemy.exc.OperationalError as exc:
      raise SourceError(f'cannot connect: {exc.orig}') from exc
    async with contextlib.aclosing(connection):
      await connection.execute(sa.text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
      yield DavicalDatabase(connection)
  finally:
    await engine.dispose()
