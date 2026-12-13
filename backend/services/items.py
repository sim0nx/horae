"""Calendar and address objects: storing, deleting and the change log behind `DAV:sync-collection`.

Every write first calls `lock_collection`, which increments the change counter of the collection: that takes the row
lock (PostgreSQL) or the write lock (SQLite), so concurrent writes to one collection run one after the other and the
checks (ETag, UID conflict) see the final state.
"""

import dataclasses
import datetime as dt
import hashlib
import urllib.parse
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.dav.errors import DavError, calendar_condition, card_condition
from backend.dav.xml import cal, card, dav, href
from backend.db.base import utcnow
from backend.db.models import Collection, CollectionKind, DavPrincipal, DeadProperty, Item, Lock, Tombstone
from backend.ical import calendar as ical
from backend.ical import vcard
from backend.services import compute, quotas
from backend.settings import DavSettings

MAX_ITEM_NAME_LENGTH = 255
MAX_MESSAGES = 1000
PART_OBJECTS = 100
PART_BYTES = 8 * 1024 * 1024


def etag_of(data: str) -> str:
  """Strong entity tag of an object.

  Args:
    data: The stored text.

  Returns:
    The tag without quotes.
  """
  return hashlib.sha256(data.encode()).hexdigest()[:40]


async def lock_collection(session: AsyncSession, collection: Collection) -> int:
  """Serialise writes to a collection and draw the next change number.

  Args:
    session: The database session.
    collection: The collection.

  Returns:
    The number of this change.

  Raises:
    DavError: 404 if the collection was deleted meanwhile.
  """
  query = sa.update(Collection).where(Collection.id == collection.id).values(sync_seq=Collection.sync_seq + 1, updated_at=utcnow())
  result = await session.execute(query.execution_options(synchronize_session=False))
  if getattr(result, 'rowcount', 0) != 1:
    raise DavError(404, 'collection not found')
  await session.refresh(collection, ['sync_seq', 'updated_at'])
  return collection.sync_seq


async def find(session: AsyncSession, collection: Collection, name: str) -> Item | None:
  """A member of a collection (read again, even if it is already in the session).

  Args:
    session: The database session.
    collection: The collection.
    name: URL segment.

  Returns:
    The object, if it exists.
  """
  query = sa.select(Item).where(Item.collection_id == collection.id, Item.name == name)
  return await session.scalar(query.execution_options(populate_existing=True))


async def in_parts(session: AsyncSession, *conditions: sa.ColumnElement[bool], order: sa.ColumnElement[Any] | None = None) -> AsyncIterator[list[Item]]:
  """Load objects bit by bit: a collection may hold more than fits into memory, several times over.

  Args:
    session: The database session.
    *conditions: Which objects.
    order: Their order; None = by name.

  Yields:
    Some of the objects; they are forgotten as soon as the caller does not hold them any more.
  """
  query = sa.select(Item.id, Item.size).where(*conditions).order_by(order if order is not None else Item.name, Item.id)
  async for part in by_id(session, [(row[0], row[1]) for row in (await session.execute(query)).all()]):
    yield part


async def by_id(session: AsyncSession, wanted: Sequence[tuple[uuid.UUID, int]]) -> AsyncIterator[list[Item]]:
  """Load certain objects bit by bit.

  Args:
    session: The database session.
    wanted: Their ids and sizes, in the wanted order.

  Yields:
    Some of the objects, in that order; those deleted meanwhile are missing.
  """
  position = 0
  while position < len(wanted):
    part: list[uuid.UUID] = []
    size = 0
    while position < len(wanted) and len(part) < PART_OBJECTS and (not part or size + wanted[position][1] <= PART_BYTES):
      part.append(wanted[position][0])
      size += wanted[position][1]
      position += 1
    found = {item.id: item for item in (await session.scalars(sa.select(Item).where(Item.id.in_(part)))).all()}
    yield [found.pop(item_id) for item_id in part if item_id in found]


def member_name(name: str) -> str:
  """Check the URL segment of a new object.

  Args:
    name: The decoded segment.

  Returns:
    The name.

  Raises:
    DavError: 403 if it cannot be used.
  """
  if not 0 < len(name) <= MAX_ITEM_NAME_LENGTH or '/' in name or name in {'.', '..'} or any(ord(char) < 0x20 or ord(char) == 0x7F for char in name):
    raise DavError(403, 'this name cannot be used')
  return name


async def _validate_calendar(collection: Collection, data: str, settings: DavSettings) -> ical.CalendarObject:
  try:
    found = await compute.run(ical.validate, data, max_attendees=settings.max_attendees)
  except ical.InvalidCalendarError as exc:
    raise calendar_condition(exc.precondition, str(exc)) from exc
  if collection.kind == CollectionKind.CALENDAR and found.component not in collection.components:
    raise calendar_condition('supported-calendar-component', f'this calendar does not store {found.component}')
  return found


async def ensure_uid_free(session: AsyncSession, collection: Collection, uid: str, existing: Item | None, *, url: str) -> None:
  """Refuse a second object with the same UID, or a changed UID.

  Args:
    session: The database session.
    collection: The collection.
    uid: UID of the new data.
    existing: The object being replaced.
    url: URL of the collection as the client sees it, with a trailing slash.

  Raises:
    DavError: 409 `no-uid-conflict` with the URL of the other object.
  """
  namespace = cal if collection.kind == CollectionKind.CALENDAR else card
  if existing is not None and existing.uid != uid:
    raise DavError(409, 'the UID of an object cannot change', namespace('no-uid-conflict'), content=(href(url + existing.name),))
  query = sa.select(Item.name).where(Item.collection_id == collection.id, Item.uid == uid)
  if existing is not None:
    query = query.where(Item.id != existing.id)
  other = await session.scalar(query)
  if other is not None:
    raise DavError(409, 'another object has this UID', namespace('no-uid-conflict'), content=(href(url + other),))


async def store(
  session: AsyncSession,
  collection: Collection,
  name: str,
  data: str,
  *,
  seq: int,
  settings: DavSettings,
  existing: Item | None,
  url: str = '',
  usage: quotas.Usage | None = None,
) -> Item:
  """Validate and write an object; the caller holds the collection lock.

  Args:
    session: The database session.
    collection: The collection.
    name: URL segment.
    data: The object, stored as is.
    seq: Change number from `lock_collection`.
    settings: DAV settings (limits).
    existing: The object being replaced.
    url: URL of the collection, for conflict messages.
    usage: What the owner stores, to enforce the limits; None = no limits (imports by the operator, scheduling).

  Returns:
    The stored object.

  Raises:
    DavError: With the violated precondition.
  """
  size = len(data.encode())
  is_card = collection.kind == CollectionKind.ADDRESSBOOK
  if size > settings.max_resource_kb * 1024:
    message = f'objects are limited to {settings.max_resource_kb} KiB'
    raise card_condition('max-resource-size', message) if is_card else calendar_condition('max-resource-size', message)

  first_start: dt.datetime | None = None
  last_end: dt.datetime | None = None
  if is_card:
    try:
      address = vcard.validate(data)
    except vcard.InvalidCardError as exc:
      raise card_condition('valid-address-data', str(exc)) from exc
    uid, component, summary = address.uid, 'VCARD', address.summary
  else:
    event = await _validate_calendar(collection, data, settings)
    uid, component, summary, first_start, last_end = event.uid, event.component, event.summary, event.first_start, event.last_end
  await ensure_uid_free(session, collection, uid, existing, url=url)
  if usage is not None:
    usage.add(objects=1 if existing is None else 0, size=size - (existing.size if existing is not None else 0))

  item = existing
  if item is None:
    await session.execute(sa.delete(Tombstone).where(Tombstone.collection_id == collection.id, Tombstone.name == name))
    item = Item(collection_id=collection.id, name=member_name(name))
    session.add(item)
  item.uid, item.component, item.summary = uid, component, summary
  item.first_start, item.last_end = first_start, last_end
  item.data, item.size, item.etag, item.seq = data, size, etag_of(data), seq
  item.updated_at = utcnow()
  await session.flush()
  return item


async def store_message(
  session: AsyncSession, inbox: Collection, data: str, uid: str, summary: str, *, sender: DavPrincipal, settings: DavSettings
) -> Item | None:
  """Put a scheduling message into an inbox (several messages may have the same UID); the oldest ones make room.

  Args:
    session: The database session.
    inbox: The inbox.
    data: The iTIP message.
    uid: UID of the event.
    summary: Summary of the event.
    sender: Who sends it.
    settings: DAV settings (the flood limit of `services.quotas`).

  Returns:
    The stored message, or None if the sender has used up the messages to this recipient for the day.
  """
  seq = await lock_collection(session, inbox)  # deliveries to one inbox run one after the other, so the count is exact
  if not await quotas.note_delivery(session, sender, inbox.owner, settings):
    return None
  item = Item(
    collection_id=inbox.id,
    name=f'{uuid.uuid4()}.ics',
    uid=uid,
    component='VEVENT',
    data=data,
    size=len(data.encode()),
    sender_id=sender.id,
    etag=etag_of(data),
    summary=summary[:500],
    seq=seq,
  )
  session.add(item)
  await session.flush()
  # many clients never delete messages; what they are about is in the calendar
  old = sa.select(Item).where(Item.collection_id == inbox.id).order_by(Item.seq.desc()).offset(MAX_MESSAGES)
  for message in (await session.scalars(old)).all():
    await delete(session, inbox, message, seq=seq)
  return item


async def delete(session: AsyncSession, collection: Collection, item: Item, *, seq: int) -> None:
  """Remove an object and remember that it was removed; the caller holds the collection lock.

  Args:
    session: The database session.
    collection: The collection.
    item: The object.
    seq: Change number from `lock_collection`.
  """
  session.add(Tombstone(collection_id=collection.id, name=item.name, seq=seq))
  await session.execute(sa.delete(Lock).where(Lock.collection_id == collection.id, Lock.item_name == item.name))
  await session.delete(item)
  await session.flush()


async def move(session: AsyncSession, source: Collection, target: Collection, item: Item, name: str, *, seqs: dict[uuid.UUID, int], url: str) -> None:
  """Move or rename an object of one owner (no scheduling); the caller holds the locks of both collections.

  Args:
    session: The database session.
    source: Its collection.
    target: The new collection (may be the same).
    item: The object.
    name: New URL segment.
    seqs: Change numbers by collection.
    url: URL of the target collection, for conflict messages.

  Raises:
    DavError: 409 if the target has another object with the UID, 403 if it does not store this component.
  """
  member_name(name)
  if target.kind == CollectionKind.CALENDAR and item.component not in target.components:
    raise calendar_condition('supported-calendar-component', f'this calendar does not store {item.component}')
  if source.id != target.id:
    await ensure_uid_free(session, target, item.uid, None, url=url)
  await session.execute(sa.delete(Tombstone).where(Tombstone.collection_id == target.id, Tombstone.name == name))
  await session.merge(Tombstone(collection_id=source.id, name=item.name, seq=seqs[source.id], deleted_at=utcnow()))
  await session.execute(sa.delete(Lock).where(Lock.collection_id == source.id, Lock.item_name == item.name))
  item.collection_id, item.name, item.updated_at = target.id, name, utcnow()
  item.seq = seqs[target.id]
  await session.flush()


async def copy_properties(session: AsyncSession, source: Item, target: Item, usage: quotas.Usage) -> None:
  """Copy the dead properties of an object (COPY and MOVE keep them, RFC 4918 §9.8.2).

  Args:
    session: The database session.
    source: The copied object.
    target: The new object.
    usage: What the owner stores; the properties are counted, as PROPPATCH counts them.

  Raises:
    DavError: 507 if the properties do not fit, before anything is copied.
  """
  rows = (await session.scalars(sa.select(DeadProperty).where(DeadProperty.item_id == source.id))).all()
  usage.add(size=sum(len(row.value.encode()) for row in rows))
  session.add_all([DeadProperty(item_id=target.id, name=row.name, value=row.value) for row in rows])
  await session.flush()


def sync_token(collection: Collection) -> str:
  """The current `DAV:sync-token`.

  Args:
    collection: The collection.

  Returns:
    An absolute URI.
  """
  return f'data:,{collection.id}/{collection.sync_seq}'


@dataclasses.dataclass(frozen=True, slots=True)
class SyncPosition:
  """How far a client has synchronised a collection.

  One change number can cover many members (an import stores all its objects under one), so a truncated
  `sync-collection` answer must be able to stop inside it (RFC 6578 §3.6): changes are ordered by number and then by
  name, in byte order, and `name` is the last member of change `seq` already reported.

  Attributes:
    seq: Every change up to this number was reported, or, with `name`, every change before it.
    name: Within change `seq`, the members up to this name were reported; None if all of them were.
  """

  seq: int
  name: str | None = None


def sync_token_at(collection: Collection, position: SyncPosition) -> str:
  """The `DAV:sync-token` of a position, also inside one change.

  Args:
    collection: The collection.
    position: How far the answer went.

  Returns:
    An absolute URI.
  """
  if position.name is None:
    return f'data:,{collection.id}/{position.seq}'
  return f'data:,{collection.id}/{position.seq}/{urllib.parse.quote(position.name, safe="")}'


def parse_sync_token(collection: Collection, token: str) -> SyncPosition:
  """The position of a sync token.

  Args:
    collection: The collection.
    token: A token from an earlier response.

  Returns:
    The position.

  Raises:
    DavError: 403 `valid-sync-token` for a foreign, future or forgotten token.
  """
  invalid = DavError(403, 'the sync token is not valid any more', dav('valid-sync-token'))
  prefix = f'data:,{collection.id}/'
  if not token.startswith(prefix):
    raise invalid
  number, inside, quoted = token.removeprefix(prefix).partition('/')
  if not (number.isascii() and number.isdigit() and len(number) < 19):
    raise invalid
  seq = int(number)
  if not inside:
    if collection.sync_floor <= seq <= collection.sync_seq:
      return SyncPosition(seq)
    raise invalid
  try:
    name = urllib.parse.unquote(quoted, errors='strict')
  except UnicodeDecodeError as exc:
    raise invalid from exc
  # inside a change, its removals must still be known: pruning forgets every removal up to `sync_floor`
  if name and len(name) <= MAX_ITEM_NAME_LENGTH and collection.sync_floor < seq <= collection.sync_seq:
    return SyncPosition(seq, name)
  raise invalid


async def prune_tombstones(session: AsyncSession, older_than_days: int) -> int:
  """Forget old deletions; sync tokens from before them become invalid.

  Args:
    session: The database session (the caller commits).
    older_than_days: How long deletions are remembered.

  Returns:
    Number of deleted rows.
  """
  cutoff = utcnow() - dt.timedelta(days=older_than_days)
  floors = (
    await session.execute(sa.select(Tombstone.collection_id, sa.func.max(Tombstone.seq)).where(Tombstone.deleted_at < cutoff).group_by(Tombstone.collection_id))
  ).all()
  for collection_id, floor in floors:
    await session.execute(sa.update(Collection).where(Collection.id == collection_id, Collection.sync_floor < floor).values(sync_floor=floor))
  result = await session.execute(sa.delete(Tombstone).where(Tombstone.deleted_at < cutoff))
  return int(getattr(result, 'rowcount', 0) or 0)
