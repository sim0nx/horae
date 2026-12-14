"""Busy time of principals, from every calendar that counts for it, and their availability (RFC 7953)."""

import datetime as dt
import logging
from collections.abc import Iterable

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import Collection, CollectionKind, DavPrincipal, Item
from backend.ical import calendar as ical
from backend.ical import freebusy, times
from backend.ical.freebusy import Period
from backend.services import collections, compute, items

logger = logging.getLogger(__name__)

# availability objects that count in one answer: a handful are normal (hours, holidays); more are ignored, so that a
# calendar filled with them cannot make every free/busy query of its owner expensive
MAX_AVAILABILITIES = 50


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


def _availability_periods(data: list[str], start: dt.datetime, end: dt.datetime, *, timezone: dt.tzinfo, limit: int) -> list[Period]:
  trees = []
  for text in data:
    try:
      trees.append(ical.parse_tree(text))
    except ical.InvalidCalendarError:
      logger.warning('cannot read a stored availability')
  return freebusy.availability_periods(trees, start, end, timezone=timezone, limit=limit)


async def busy_in(
  session: AsyncSession,
  calendars: Iterable[Collection],
  start: dt.datetime,
  end: dt.datetime,
  *,
  exclude_uid: str | None = None,
  limit: int = 3000,
  availability: Iterable[str] = (),
) -> list[Period]:
  """Busy time of some calendars, with the availability stored in them (RFC 7953 §7.2.3).

  Args:
    session: The database session.
    calendars: The calendars.
    start: Start of the window.
    end: End of the window.
    exclude_uid: An event to leave out.
    limit: Most instances per event.
    availability: Further availability objects (the `CALDAV:calendar-availability` of an inbox, RFC 7953 §7.2.5).

  Returns:
    The periods, merged.
  """
  calendars = list(calendars)
  periods = await _booked(session, calendars, start, end, exclude_uid=exclude_uid, limit=limit)
  periods += await _marked(session, calendars, start, end, list(availability), limit=limit)
  return freebusy.merge(periods)


async def _booked(
  session: AsyncSession, calendars: list[Collection], start: dt.datetime, end: dt.datetime, *, exclude_uid: str | None, limit: int
) -> list[Period]:
  # the time events and stored VFREEBUSY take
  periods: list[Period] = []
  for calendar in calendars:
    address = f'mailto:{calendar.owner.email}' if calendar.owner.email is not None else None
    timezone = times.timezone_of(calendar.timezone)
    conditions = (Item.collection_id == calendar.id, Item.component.in_(('VEVENT', 'VFREEBUSY')), in_range(start, end))
    async for part in items.in_parts(session, *conditions):
      data = [item.data for item in part]
      periods += await compute.run(_busy_periods, data, start, end, timezone=timezone, address=address, exclude_uid=exclude_uid, limit=limit)
  return periods


async def _marked(session: AsyncSession, calendars: list[Collection], start: dt.datetime, end: dt.datetime, marked: list[str], *, limit: int) -> list[Period]:
  # the availability stored in the calendars and given by the caller; priorities apply across all of them, so they are
  # calculated together, floating times in the first calendar's zone
  for calendar in calendars:
    found = sa.select(Item.data).where(Item.collection_id == calendar.id, Item.component == 'VAVAILABILITY', in_range(start, end))
    marked += (await session.scalars(found.order_by(Item.id).limit(MAX_AVAILABILITIES + 1))).all()
  if len(marked) > MAX_AVAILABILITIES:
    logger.warning('more than %d availability objects in one free/busy answer; the rest is ignored', MAX_AVAILABILITIES)
  if not marked:
    return []
  timezone = times.timezone_of(calendars[0].timezone if calendars else None)
  return await compute.run(_availability_periods, marked[:MAX_AVAILABILITIES], start, end, timezone=timezone, limit=limit)


async def _counted(session: AsyncSession, principal: DavPrincipal) -> tuple[list[Collection], list[str]]:
  # the calendars that count for a principal's busy time, and the availability of its inbox
  calendars = [row for row in await collections.owned(session, principal, CollectionKind.CALENDAR) if not row.transparent]
  inboxes = await collections.owned(session, principal, CollectionKind.INBOX)
  return calendars, [row.availability for row in inboxes if row.availability is not None]


async def unavailable_of(session: AsyncSession, principal: DavPrincipal, start: dt.datetime, end: dt.datetime, *, limit: int = 3000) -> list[Period]:
  """The time a principal's availability marks busy (RFC 7953), without its events.

  Args:
    session: The database session.
    principal: The principal.
    start: Start of the window.
    end: End of the window.
    limit: Most instances per AVAILABLE series.

  Returns:
    The periods, merged.
  """
  calendars, availability = await _counted(session, principal)
  return freebusy.merge(await _marked(session, calendars, start, end, availability, limit=limit))


async def busy_of(
  session: AsyncSession,
  principal: DavPrincipal,
  start: dt.datetime,
  end: dt.datetime,
  *,
  exclude_uid: str | None = None,
  limit: int = 3000,
  with_availability: bool = True,
) -> list[Period]:
  """Busy time of a principal: all own calendars that are not marked transparent, and the availability of its inbox.

  Args:
    session: The database session.
    principal: The principal.
    start: Start of the window.
    end: End of the window.
    exclude_uid: An event to leave out.
    limit: Most instances per event.
    with_availability: Include the time its availability marks (RFC 7953); without, only what is booked.

  Returns:
    The periods, merged.
  """
  calendars, availability = await _counted(session, principal)
  if not with_availability:
    return freebusy.merge(await _booked(session, calendars, start, end, exclude_uid=exclude_uid, limit=limit))
  return await busy_in(session, calendars, start, end, exclude_uid=exclude_uid, limit=limit, availability=availability)
