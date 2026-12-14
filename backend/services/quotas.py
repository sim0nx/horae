"""Limits per owner, so that one account cannot fill the storage of everybody."""

import dataclasses
import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy import orm
from sqlalchemy.ext.asyncio import AsyncSession

from backend.dav.errors import DavError
from backend.dav.xml import dav
from backend.db.base import utcnow
from backend.db.models import Binding, Collection, CollectionKind, DavPrincipal, DeadProperty, Item, MessageCount
from backend.settings import DavSettings

_COUNTED = (CollectionKind.CALENDAR, CollectionKind.ADDRESSBOOK)
MAX_PROPERTIES = 100
MAX_PROPERTY_NAME = 500
MAX_PROPERTY_BYTES = 64 * 1024


def exceeded(message: str) -> DavError:
  """507 with `DAV:quota-not-exceeded` (RFC 4331 §6).

  Args:
    message: Which limit.

  Returns:
    The error.
  """
  return DavError(507, message, dav('quota-not-exceeded'))


@dataclasses.dataclass(slots=True)
class Usage:
  """What an owner stores; kept up to date while several objects are written.

  Attributes:
    objects: Number of calendar and address objects.
    size: Their bytes, with the properties clients stored.
    settings: The limits.
  """

  objects: int
  size: int
  settings: DavSettings

  def add(self, *, objects: int = 0, size: int = 0) -> None:
    """Count something new; what makes it smaller is always allowed.

    Args:
      objects: Additional objects.
      size: Additional bytes.

    Raises:
      DavError: 507 if that is more than allowed.
    """
    if not self.fits(objects=objects, size=size):
      raise exceeded('the owner of this collection has reached the limit of stored data')
    self.objects += objects
    self.size += size

  def fits(self, *, objects: int = 0, size: int = 0) -> bool:
    """Whether something new is within the limits.

    Args:
      objects: Additional objects.
      size: Additional bytes.

    Returns:
      True if it is.
    """
    most, most_bytes = self.settings.max_objects, self.settings.max_storage_mb * 1024 * 1024
    return (objects <= 0 or self.objects + objects <= most) and (size <= 0 or self.size + size <= most_bytes)


def octets(session: AsyncSession, column: orm.QueryableAttribute[str] | orm.QueryableAttribute[str | None]) -> sa.ColumnElement[Any]:
  """The bytes of a text column, not its characters: limits are in bytes, as `Item.size` is.

  PostgreSQL has `octet_length`; a CAST to bytea there would read backslashes as escapes and fail on text with a backslash.
  SQLite counts the bytes of a text CAST to a BLOB.

  Args:
    session: The database session (for its dialect).
    column: The column.

  Returns:
    The expression.
  """
  if session.get_bind().dialect.name == 'postgresql':
    return sa.func.octet_length(column)
  return sa.func.length(sa.cast(column, sa.LargeBinary))


async def usage(session: AsyncSession, owner_id: uuid.UUID, settings: DavSettings) -> Usage:
  """Count what an owner stores. Messages in the inbox do not count: others put them there.

  Args:
    session: The database session.
    owner_id: The principal.
    settings: The limits.

  Returns:
    The usage.
  """
  owned = sa.select(Collection.id).where(Collection.owner_id == owner_id, Collection.kind.in_(_COUNTED))
  inside = Item.collection_id.in_(owned)
  objects, size = (await session.execute(sa.select(sa.func.count(), sa.func.coalesce(sa.func.sum(Item.size), 0)).where(inside))).one()
  # the properties clients stored, and the availability of the inbox, count in bytes
  length = sa.select(sa.func.coalesce(sa.func.sum(octets(session, DeadProperty.value)), 0))
  of_collections = await session.scalar(length.where(DeadProperty.collection_id.in_(owned))) or 0
  of_items = await session.scalar(length.where(DeadProperty.item_id.in_(sa.select(Item.id).where(inside)))) or 0
  hours = octets(session, Collection.availability)
  of_availability = await session.scalar(sa.select(sa.func.coalesce(sa.func.sum(hours), 0)).where(Collection.owner_id == owner_id)) or 0
  return Usage(int(objects), int(size) + int(of_collections) + int(of_items) + int(of_availability), settings)


async def check_collections(session: AsyncSession, owner: DavPrincipal, settings: DavSettings) -> None:
  """Refuse another calendar or address book.

  Args:
    session: The database session.
    owner: The owner.
    settings: The limits.

  Raises:
    DavError: 507 if there are enough.
  """
  query = sa.select(sa.func.count()).where(Collection.owner_id == owner.id, Collection.kind.in_(_COUNTED))
  if (await session.scalar(query) or 0) >= settings.max_collections:
    raise exceeded(f'at most {settings.max_collections} calendars and address books are allowed')


async def may_bind(session: AsyncSession, principal: DavPrincipal, settings: DavSettings) -> bool:
  """Whether another shared collection fits into the homes of a principal.

  Args:
    session: The database session.
    principal: Whose homes.
    settings: The limits.

  Returns:
    False if there are enough.
  """
  return (await session.scalar(sa.select(sa.func.count()).where(Binding.principal_id == principal.id)) or 0) < settings.max_collections


async def check_bindings(session: AsyncSession, principal: DavPrincipal, settings: DavSettings) -> None:
  """Refuse another shared collection.

  Args:
    session: The database session.
    principal: In whose homes.
    settings: The limits.

  Raises:
    DavError: 507 if there are enough.
  """
  if not await may_bind(session, principal, settings):
    raise exceeded(f'at most {settings.max_collections} shared collections can be shown')


async def is_flooding(session: AsyncSession, sender: DavPrincipal, recipient: DavPrincipal, settings: DavSettings) -> bool:
  """Whether a sender has used up the messages to one recipient for a day.

  The counter of delivered messages survives the trimming of the inbox: deleting messages does not make room again.

  Args:
    session: The database session.
    sender: Who sends.
    recipient: Who receives.
    settings: The limits.

  Returns:
    True if nothing new may arrive.
  """
  count = await session.scalar(
    sa.select(MessageCount.count).where(MessageCount.sender_id == sender.id, MessageCount.recipient_id == recipient.id, MessageCount.day == utcnow().date())
  )
  return (count or 0) >= settings.max_messages_per_day


async def note_delivery(session: AsyncSession, sender: DavPrincipal, recipient: DavPrincipal, settings: DavSettings) -> bool:
  """Count a scheduling message that is about to go into an inbox.

  The caller holds the lock of the inbox, so deliveries to one inbox never race, and the count survives trimming.

  Args:
    session: The database session.
    sender: Who sends.
    recipient: Who receives.
    settings: The limits.

  Returns:
    True if the message was counted and may be stored, False at the limit of the day (nothing counted).
  """
  day = utcnow().date()
  row = await session.scalar(
    sa.select(MessageCount).where(MessageCount.sender_id == sender.id, MessageCount.recipient_id == recipient.id, MessageCount.day == day)
  )
  if row is None:
    session.add(MessageCount(sender_id=sender.id, recipient_id=recipient.id, day=day, count=1))
    return True
  if row.count >= settings.max_messages_per_day:
    return False
  row.count += 1
  return True
