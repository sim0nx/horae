"""The optional free/busy address of a calendar: the only thing about a calendar that works without an account.

Off unless the administrator allows it (`dav.public_free_busy`) and the owner of a calendar switches it on for that
calendar. This module and `backend.api.free_busy` are all there is to it: the DAV tree and its access rules know nothing
of these addresses and always need an account.
"""

import datetime as dt
import hashlib
import secrets

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.base import utcnow
from backend.db.models import Collection, FreeBusyLink, User, UserStatus
from backend.ical import freebusy
from backend.ical.freebusy import BusyType, Period
from backend.services import freebusy as freebusy_service

# fixed: visitors cannot look further back or ahead
PAST = dt.timedelta(days=1)
FUTURE = dt.timedelta(days=90)


def _hash(token: str) -> str:
  return hashlib.sha256(token.encode()).hexdigest()


async def get(session: AsyncSession, calendar: Collection) -> FreeBusyLink | None:
  """The address of a calendar.

  Args:
    session: The database session.
    calendar: The calendar.

  Returns:
    The stored row, None if it is switched off.
  """
  return await session.scalar(sa.select(FreeBusyLink).where(FreeBusyLink.collection_id == calendar.id))


async def switch_on(session: AsyncSession, calendar: Collection) -> str:
  """Create the address of a calendar; an earlier one stops working.

  Args:
    session: The database session.
    calendar: The calendar.

  Returns:
    The secret part of the address, which is not stored.
  """
  await switch_off(session, calendar)
  token = secrets.token_urlsafe(32)
  session.add(FreeBusyLink(collection_id=calendar.id, token_hash=_hash(token)))
  await session.flush()
  return token


async def switch_off(session: AsyncSession, calendar: Collection) -> None:
  """Delete the address of a calendar.

  Args:
    session: The database session.
    calendar: The calendar.
  """
  await session.execute(sa.delete(FreeBusyLink).where(FreeBusyLink.collection_id == calendar.id))


async def busy_times(session: AsyncSession, token: str, *, limit: int) -> str | None:
  """What a visitor with the address sees: when the calendar is busy, without any name, title, or kind of busy.

  Args:
    session: The database session.
    token: The secret part of the address.
    limit: Most instances per event.

  Returns:
    A VFREEBUSY, None if there is no such address or the account of the owner is not active.
  """
  link = await session.scalar(sa.select(FreeBusyLink).where(FreeBusyLink.token_hash == _hash(token)))
  if link is None:
    return None
  calendar = link.collection
  if calendar.owner.user_id is not None:
    status = await session.scalar(sa.select(User.status).where(User.id == calendar.owner.user_id))
    if status != UserStatus.ACTIVE:
      return None
  now = utcnow()
  start, end = now - PAST, now + FUTURE
  periods = await freebusy_service.busy_in(session, [calendar], start, end, limit=limit)
  return freebusy.to_vcalendar([Period(period.start, period.end, BusyType.BUSY) for period in periods], start, end, now=now)
