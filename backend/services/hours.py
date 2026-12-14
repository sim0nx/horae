"""Working hours as the web interface edits them: weekday slots in one timezone, stored as a VAVAILABILITY (RFC 7953).

The web interface writes the `CALDAV:calendar-availability` of an inbox through here. Clients may store any
VAVAILABILITY there; one the web interface did not write is shown as set by an application and only replaced or removed
as a whole.
"""

import dataclasses
import datetime as dt
import re

from sqlalchemy.ext.asyncio import AsyncSession

from backend.dav.errors import DavError
from backend.db.base import utcnow
from backend.db.models import Collection
from backend.ical import calendar as ical
from backend.ical import times
from backend.services import collections, quotas
from backend.settings import DavSettings

# the UID tells hours written here from those of a client
UID_PREFIX = 'horae-hours-'
_DAYS = ('MO', 'TU', 'WE', 'TH', 'FR', 'SA', 'SU')
# a Monday in the past: every slot starts in its week and repeats weekly
_WEEK = dt.date(2024, 1, 1)
_TIME = re.compile(r'([01][0-9]|2[0-3]):([0-5][0-9])|24:00')
MAX_SLOTS = 50


@dataclasses.dataclass(frozen=True, slots=True)
class Slot:
  """Hours on one weekday.

  Attributes:
    day: 0 is Monday, 6 Sunday.
    start: `HH:MM`.
    end: `HH:MM` after the start; `24:00` is the end of the day.
  """

  day: int
  start: str
  end: str


@dataclasses.dataclass(frozen=True, slots=True)
class Hours:
  """Working hours.

  Attributes:
    timezone: IANA timezone of the times.
    slots: The hours, outside of which the time is unavailable.
  """

  timezone: str
  slots: list[Slot]


def _minutes(text: str) -> int:
  if not _TIME.fullmatch(text):
    raise DavError(422, f'{text[:10]} is not a time (HH:MM)')
  hours, minutes = text.split(':')
  return int(hours) * 60 + int(minutes)


def _stamp(day: int, minutes: int) -> str:
  moment = dt.datetime.combine(_WEEK, dt.time()) + dt.timedelta(days=day, minutes=minutes)
  return moment.strftime('%Y%m%dT%H%M%S')


def build(hours: Hours, owner_id: str) -> str:
  """The VAVAILABILITY of working hours.

  Args:
    hours: The hours.
    owner_id: Whose they are (part of the UID).

  Returns:
    An iCalendar object with the definition of its timezone.

  Raises:
    DavError: 422 for an unknown timezone, a time that is not one, or too many slots.
  """
  if times.timezone_by_id(hours.timezone) is None:
    raise DavError(422, f'unknown timezone {hours.timezone[:64]}')
  if len(hours.slots) > MAX_SLOTS:
    raise DavError(422, f'at most {MAX_SLOTS} slots')
  uid = f'{UID_PREFIX}{owner_id}'
  stamp = times.format_utc(utcnow())
  lines = ['BEGIN:VAVAILABILITY', f'UID:{uid}', f'DTSTAMP:{stamp}', 'BUSYTYPE:BUSY-UNAVAILABLE']
  for number, slot in enumerate(sorted(hours.slots, key=lambda item: (item.day, item.start))):
    start, end = _minutes(slot.start), _minutes(slot.end)
    if not 0 <= slot.day <= 6 or end <= start:
      raise DavError(422, 'each slot needs a weekday and an end after its start')
    lines += [
      'BEGIN:AVAILABLE',
      f'UID:{uid}-{number}',
      f'DTSTAMP:{stamp}',
      f'DTSTART;TZID={hours.timezone}:{_stamp(slot.day, start)}',
      f'DTEND;TZID={hours.timezone}:{_stamp(slot.day, end)}',
      f'RRULE:FREQ=WEEKLY;BYDAY={_DAYS[slot.day]}',
      'END:AVAILABLE',
    ]
  lines.append('END:VAVAILABILITY')
  text = ''.join(f'{line}\r\n' for line in ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//horae//CalDAV server//EN', *lines, 'END:VCALENDAR'])
  return ical.with_timezones(text)


def read(text: str | None) -> Hours | None:
  """Working hours as written by `build`.

  Args:
    text: A stored `CALDAV:calendar-availability`.

  Returns:
    The hours; None if there are none or they were written by a client in a form of its own.
  """
  if text is None:
    return None
  try:
    tree = ical.parse_tree(text)
  except ical.InvalidCalendarError:
    return None
  availability = next((child for child in tree.children if child.name == 'VAVAILABILITY'), None)
  if availability is None or not availability.value('UID').startswith(UID_PREFIX):
    return None
  slots: list[Slot] = []
  zone = ''
  for child in availability.children:
    start, end = child.get('DTSTART'), child.get('DTEND')
    if start is None or end is None:
      return None
    zone = start.param('TZID') or zone
    first = dt.datetime.strptime(start.value, '%Y%m%dT%H%M%S').replace(tzinfo=dt.UTC)  # wall-clock times; only their distance counts
    last = dt.datetime.strptime(end.value, '%Y%m%dT%H%M%S').replace(tzinfo=dt.UTC)
    minutes = int((last - dt.datetime.combine(first.date(), dt.time(), tzinfo=dt.UTC)).total_seconds() // 60)
    slots.append(Slot((first.date() - _WEEK).days, first.strftime('%H:%M'), '24:00' if minutes == 1440 else f'{minutes // 60:02}:{minutes % 60:02}'))
  return Hours(zone, slots)


def is_custom(text: str | None) -> bool:
  """Whether an availability was stored by a client in a form the web interface does not edit.

  Args:
    text: A stored `CALDAV:calendar-availability`.

  Returns:
    True if there is one and `read` cannot show it.
  """
  return text is not None and read(text) is None


async def store(session: AsyncSession, inbox: Collection, hours: Hours | None, settings: DavSettings) -> None:
  """Set or remove the working hours of an inbox's owner; they count in the owner's storage.

  Args:
    session: The database session.
    inbox: The scheduling inbox.
    hours: The hours; None removes them.
    settings: DAV settings.
  """
  text = await collections.check_availability(build(hours, str(inbox.owner_id)), settings) if hours is not None else None
  before = len(inbox.availability.encode()) if inbox.availability is not None else 0
  (await quotas.usage(session, inbox.owner_id, settings)).add(size=(len(text.encode()) if text is not None else 0) - before)
  inbox.availability = text
