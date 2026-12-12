"""Date and time values: conversion to UTC ranges and iCalendar text."""

import datetime as dt
import functools
import re
import zoneinfo

import icalendar

Moment = dt.datetime | dt.date
UTC_FORMAT = '%Y%m%dT%H%M%SZ'
_UTC_RE = re.compile(r'^\d{8}T\d{6}Z$')
# floating and all-day values can mean any of these instants, depending on the reader's timezone
MAX_OFFSET = dt.timedelta(hours=14)


def parse_utc(value: str) -> dt.datetime:
  """Parse a `date with UTC time` value.

  Args:
    value: E.g. `20260101T000000Z`.

  Returns:
    The aware datetime.

  Raises:
    ValueError: If it has another form.
  """
  if not _UTC_RE.match(value):
    raise ValueError(f'{value!r} is not a UTC date-time')
  return dt.datetime.strptime(value, UTC_FORMAT).replace(tzinfo=dt.UTC)


def format_utc(value: dt.datetime) -> str:
  """Write an aware datetime in UTC.

  Args:
    value: The datetime.

  Returns:
    E.g. `20260101T000000Z`.
  """
  return value.astimezone(dt.UTC).strftime(UTC_FORMAT)


def is_date(value: Moment) -> bool:
  """Whether a value is an all-day DATE.

  Args:
    value: The value.

  Returns:
    True for dates without a time.
  """
  return not isinstance(value, dt.datetime)


def to_utc(value: Moment, timezone: dt.tzinfo) -> dt.datetime:
  """The instant of a value; dates start at midnight, floating times are read in `timezone`.

  Args:
    value: The value.
    timezone: Timezone of dates and floating times.

  Returns:
    The aware UTC datetime.
  """
  if not isinstance(value, dt.datetime):
    value = dt.datetime.combine(value, dt.time())
  if value.tzinfo is None:
    value = value.replace(tzinfo=timezone)
  return value.astimezone(dt.UTC)


def slack(value: Moment) -> dt.timedelta:
  """How far a value may be off when it is indexed as UTC.

  Args:
    value: The value.

  Returns:
    Zero for instants, the largest UTC offset for dates and floating times.
  """
  return dt.timedelta() if isinstance(value, dt.datetime) and value.tzinfo is not None else MAX_OFFSET


def timezone_of(text: str | None) -> dt.tzinfo:
  """The timezone of a `CALDAV:calendar-timezone` value.

  Args:
    text: An iCalendar object with a VTIMEZONE, or None.

  Returns:
    The timezone; UTC if there is none or it cannot be read.
  """
  if text is None or not text.strip():
    return dt.UTC
  try:
    calendar = icalendar.Calendar.from_ical(text)
    zone = calendar.walk('VTIMEZONE')[0]
  except (ValueError, IndexError):
    return dt.UTC
  named = timezone_by_id(str(zone.get('TZID', '')))
  if named is not None:
    return named
  if not isinstance(zone, icalendar.Timezone):
    return dt.UTC
  try:
    found = zone.to_tz()
  except (ValueError, KeyError, AttributeError):
    return dt.UTC
  return found if isinstance(found, dt.tzinfo) else dt.UTC


def timezone_by_id(tzid: str) -> dt.tzinfo | None:
  """A timezone of the IANA database.

  Args:
    tzid: Its name.

  Returns:
    The timezone, or None if the name is unknown.
  """
  try:
    return zoneinfo.ZoneInfo(tzid)
  except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
    return None


@functools.lru_cache(maxsize=1024)  # building one takes milliseconds, and objects may name many
def vtimezone(tzid: str) -> str:
  """An iCalendar object holding the VTIMEZONE of an IANA timezone.

  Args:
    tzid: Its name.

  Returns:
    The object.

  Raises:
    ValueError: If the name is unknown.
  """
  if timezone_by_id(tzid) is None:
    raise ValueError(f'unknown timezone {tzid!r}')
  calendar = icalendar.Calendar()
  calendar.add('VERSION', '2.0')
  calendar.add('PRODID', '-//horae//EN')
  calendar.add_component(icalendar.Timezone.from_tzid(tzid))
  return str(calendar.to_ical(), 'utf-8')
