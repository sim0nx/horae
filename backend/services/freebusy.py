"""Busy time of principals, from every calendar that counts for it."""

import datetime as dt
from collections.abc import Iterable

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import Collection, CollectionKind, DavPrincipal, Item
from backend.ical import calendar as ical
from backend.ical import freebusy, times
from backend.ical.freebusy import Period
from backend.services import collections, compute, items


def in_range(start: dt.datetime | None, end: dt.datetime | None) -> sa.ColumnElement[bool]:
  """Database condition for objects that may overlap a window (a superset; the exact test follows).

  Args:
    start: Start of the window.
    end: End of the window.

  Returns:
    The condition.
  """
  conditions: list[sa.ColumnElement[bool]] = [sa.true()]
  if end is not None:
    conditions.append(sa.or_(Item.first_start.is_(None), Item.first_start < end))
  if start is not None:
    conditions.append(sa.or_(Item.last_end.is_(None), Item.last_end >= start))
  return sa.and_(*conditions)


def _busy_periods(
  data: list[str], start: dt.datetime, end: dt.datetime, *, timezone: dt.tzinfo, address: str | None, exclude_uid: str | None, limit: int
) -> list[Period]:
  trees = (ical.parse_tree(text) for text in data)
  return freebusy.busy_periods(trees, start, end, timezone=timezone, address=address, exclude_uid=exclude_uid, limit=limit)


async def busy_in(
  session: AsyncSession, calendars: Iterable[Collection], start: dt.datetime, end: dt.datetime, *, exclude_uid: str | None = None, limit: int = 3000
) -> list[Period]:
  """Busy time of some calendars.

  Args:
    session: The database session.
    calendars: The calendars.
    start: Start of the window.
    end: End of the window.
    exclude_uid: An event to leave out.
    limit: Most instances per event.

  Returns:
    The periods, merged.
  """
  periods: list[Period] = []
  for calendar in calendars:
    address = f'mailto:{calendar.owner.email}' if calendar.owner.email is not None else None
    timezone = times.timezone_of(calendar.timezone)
    conditions = (Item.collection_id == calendar.id, Item.component.in_(('VEVENT', 'VFREEBUSY')), in_range(start, end))
    async for part in items.in_parts(session, *conditions):
      data = [item.data for item in part]
      periods += await compute.run(_busy_periods, data, start, end, timezone=timezone, address=address, exclude_uid=exclude_uid, limit=limit)
  return freebusy.merge(periods)


async def busy_of(
  session: AsyncSession, principal: DavPrincipal, start: dt.datetime, end: dt.datetime, *, exclude_uid: str | None = None, limit: int = 3000
) -> list[Period]:
  """Busy time of a principal: all own calendars that are not marked transparent.

  Args:
    session: The database session.
    principal: The principal.
    start: Start of the window.
    end: End of the window.
    exclude_uid: An event to leave out.
    limit: Most instances per event.

  Returns:
    The periods, merged.
  """
  calendars = [row for row in await collections.owned(session, principal, CollectionKind.CALENDAR) if not row.transparent]
  return await busy_in(session, calendars, start, end, exclude_uid=exclude_uid, limit=limit)
