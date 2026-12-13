"""WebDAV locks (RFC 4918 §6): which ones cover something, and the web interface respecting them."""

import math

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.dav.errors import DavError
from backend.db.base import utcnow
from backend.db.models import Collection, Lock


async def covering(session: AsyncSession, collection: Collection, name: str | None = None, *, membership: bool = False) -> list[Lock]:
  """Unexpired locks on a collection or one of its objects.

  Args:
    session: The database session.
    collection: The collection.
    name: The object; None = the collection itself.
    membership: The object is added or removed, which every lock of the collection covers, not only those of infinite depth.

  Returns:
    The locks.
  """
  scope: sa.ColumnElement[bool] = Lock.item_name.is_(None)
  if name is not None:
    scope = sa.or_(Lock.item_name == name, Lock.item_name.is_(None) if membership else sa.and_(Lock.item_name.is_(None), Lock.infinite.is_(True)))
  return list((await session.scalars(sa.select(Lock).where(Lock.collection_id == collection.id, Lock.expires_at > utcnow(), scope))).all())


def refuse(locks: list[Lock]) -> None:
  """Refuse a change from the web interface, which holds no lock tokens.

  Args:
    locks: What covers the changed thing.

  Raises:
    DavError: 423 if there is a lock.
  """
  if locks:
    minutes = math.ceil(max((lock.expires_at - utcnow()).total_seconds() for lock in locks) / 60)
    raise DavError(423, f'a calendar application has locked this; try again later (the lock ends in {max(minutes, 1)} minutes at the latest)')


async def check(session: AsyncSession, collection: Collection, name: str | None = None, *, membership: bool = False) -> None:
  """Refuse a change from the web interface while a lock covers it.

  Args:
    session: The database session.
    collection: The collection.
    name: The object; None = the collection itself.
    membership: The object is added or removed.
  """
  refuse(await covering(session, collection, name, membership=membership))


async def check_everything(session: AsyncSession, collection: Collection) -> None:
  """Refuse a change of many objects while any of them or the collection is locked.

  Args:
    session: The database session.
    collection: The collection.
  """
  refuse(list((await session.scalars(sa.select(Lock).where(Lock.collection_id == collection.id, Lock.expires_at > utcnow()))).all()))
