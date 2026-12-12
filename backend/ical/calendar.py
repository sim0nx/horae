"""Validation of calendar objects (RFC 5545, RFC 4791 §4.1) and recurrence expansion."""

import dataclasses
import datetime as dt
import re
from collections.abc import Iterator
from typing import Any

import icalendar
import recurring_ical_events

from backend.ical import contentlines, times
from backend.ical.contentlines import Component

MAIN_COMPONENTS = ('VEVENT', 'VTODO', 'VJOURNAL')
ALL_COMPONENTS = (*MAIN_COMPONENTS, 'VFREEBUSY', 'VAVAILABILITY')
DAY = dt.timedelta(days=1)
MAX_UID_LENGTH = 1000
MAX_PER_DAY = 288  # every five minutes
MIN_DATE = dt.datetime(1900, 1, 1, tzinfo=dt.UTC)
MAX_DATE = dt.datetime(2200, 1, 1, tzinfo=dt.UTC)
_BEGIN = re.compile(r'^BEGIN:', re.IGNORECASE | re.MULTILINE)
# RFC 5545 §3.6.x: at most once per component
SINGLE_PROPS = ('UID', 'DTSTAMP', 'DTSTART', 'DTEND', 'DUE', 'DURATION', 'SUMMARY', 'ORGANIZER', 'RECURRENCE-ID', 'SEQUENCE', 'STATUS', 'TRANSP', 'CLASS')


class InvalidCalendarError(ValueError):
  """The data is not a valid calendar object resource.

  Args:
    message: What is wrong.
    precondition: The violated CalDAV precondition (RFC 4791 §5.3.2.1).
  """

  def __init__(self, message: str, precondition: str = 'valid-calendar-data') -> None:
    super().__init__(message)
    self.precondition = precondition


@dataclasses.dataclass(frozen=True, slots=True)
class CalendarObject:
  """A validated calendar object.

  Attributes:
    uid: Its UID.
    component: Type of its main components.
    summary: SUMMARY of the master.
    first_start: Index start (see `Item.first_start`).
    last_end: Index end (see `Item.last_end`).
    tree: The parsed content lines.
  """

  uid: str
  component: str
  summary: str
  first_start: dt.datetime | None
  last_end: dt.datetime | None
  tree: Component


def main_components(tree: Component) -> list[Component]:
  """The components that are not timezones.

  Args:
    tree: A VCALENDAR.

  Returns:
    The components (master and overrides).
  """
  return [child for child in tree.children if child.name != 'VTIMEZONE']


def master_of(tree: Component) -> Component:
  """The component without RECURRENCE-ID, or the first override if there is none.

  Args:
    tree: A VCALENDAR with at least one main component.

  Returns:
    The component.
  """
  components = main_components(tree)
  return next((component for component in components if component.get('RECURRENCE-ID') is None), components[0])


def parse_tree(text: str) -> Component:
  """Read stored data.

  Args:
    text: An iCalendar object.

  Returns:
    The VCALENDAR.

  Raises:
    InvalidCalendarError: If it is not exactly one VCALENDAR.
  """
  try:
    roots = contentlines.parse(text)
  except contentlines.ContentLineError as exc:
    raise InvalidCalendarError(str(exc)) from exc
  if len(roots) != 1 or roots[0].name != 'VCALENDAR':
    raise InvalidCalendarError('expected exactly one VCALENDAR')
  return roots[0]


def _check_structure(tree: Component) -> tuple[str, str]:
  version = tree.get('VERSION')
  if version is None or version.value.strip() != '2.0':
    raise InvalidCalendarError('VERSION must be 2.0')
  if tree.get('PRODID') is None:
    raise InvalidCalendarError('PRODID is missing')
  if tree.get('METHOD') is not None:
    raise InvalidCalendarError('stored calendar objects must not have a METHOD', 'valid-calendar-object-resource')
  components = main_components(tree)
  if not components:
    raise InvalidCalendarError('the calendar has no component', 'valid-calendar-object-resource')
  if len({component.name for component in components}) != 1:
    raise InvalidCalendarError('all components must have the same type', 'valid-calendar-object-resource')
  uids = {component.value('UID') for component in components}
  if len(uids) != 1 or '' in uids:
    raise InvalidCalendarError('all components must have the same UID', 'valid-calendar-object-resource')
  recurrence_ids = [prop.value if (prop := component.get('RECURRENCE-ID')) is not None else None for component in components]
  if len(set(recurrence_ids)) != len(recurrence_ids):
    raise InvalidCalendarError('several components describe the same instance', 'valid-calendar-object-resource')
  uid = uids.pop()
  if len(uid) > MAX_UID_LENGTH:
    raise InvalidCalendarError('the UID is too long')
  return components[0].name, uid


def _check_component(component: Component) -> None:
  name = component.name
  for prop in SINGLE_PROPS:
    if len(component.all(prop)) > 1:
      raise InvalidCalendarError(f'{name} has more than one {prop}')
  if component.get('DTSTAMP') is None:
    raise InvalidCalendarError(f'{name} has no DTSTAMP')
  if name == 'VEVENT' and component.get('DTSTART') is None:
    raise InvalidCalendarError('VEVENT has no DTSTART')
  end = {'VEVENT': 'DTEND', 'VTODO': 'DUE'}.get(name)
  if end is not None and component.get(end) is not None and component.get('DURATION') is not None:
    raise InvalidCalendarError(f'{name} has both {end} and DURATION')
  if component.get('RRULE') is not None and component.get('DTSTART') is None:
    raise InvalidCalendarError(f'{name} has an RRULE but no DTSTART')


def _undefined_timezones(tree: Component) -> set[str]:
  defined = {child.value('TZID') for child in tree.children if child.name == 'VTIMEZONE'}

  def visit(component: Component) -> Iterator[str]:
    for prop in component.props:
      tzid = prop.param('TZID')
      if tzid is not None:
        yield tzid
    for child in component.children:
      yield from visit(child)

  return {tzid for component in main_components(tree) for tzid in visit(component)} - defined


def _check_timezones(tree: Component) -> None:
  missing = _undefined_timezones(tree)
  if missing:
    raise InvalidCalendarError(f'no VTIMEZONE for TZID {min(missing)}')


def with_timezones(data: str) -> str:
  """Add the VTIMEZONE of IANA timezones an object uses without defining them.

  RFC 5545 §3.6.5 requires the definition, but many programs leave it out; what is stored and given to others is complete.

  Args:
    data: The object as sent.

  Returns:
    The object; unchanged if nothing is missing, the timezone is unknown or the data is not iCalendar (then the
    validation says so).
  """
  if 'TZID' not in data:
    return data
  try:
    roots = contentlines.parse(data)
  except contentlines.ContentLineError:
    return data
  missing = sorted(tzid for root in roots for tzid in _undefined_timezones(root) if times.timezone_by_id(tzid) is not None)
  children = list(_BEGIN.finditer(data))[1:2]
  if not missing or not children:
    return data
  added = ''.join(contentlines.serialize(contentlines.parse(times.vtimezone(tzid))[0].children[0]) for tzid in missing)
  position = children[0].start()
  return f'{data[:position]}{added}{data[position:]}'


def to_icalendar(tree: Component) -> icalendar.Calendar:
  """The object for the icalendar library (date arithmetic, recurrence).

  Args:
    tree: A VCALENDAR.

  Returns:
    The calendar.

  Raises:
    InvalidCalendarError: If a value cannot be read.
  """
  try:
    calendar = icalendar.Calendar.from_ical(contentlines.serialize(tree))
  except (ValueError, KeyError, IndexError, TypeError) as exc:
    raise InvalidCalendarError(str(exc)) from exc
  for component in calendar.walk():
    if component.errors:
      name, message = component.errors[0]
      raise InvalidCalendarError(f'{component.name}: invalid {name}: {message}')
  return calendar


def _moment(component: Any, name: str) -> times.Moment | None:  # icalendar components are loosely typed
  value = component.get(name)
  found = getattr(value, 'dt', None)
  return found if isinstance(found, dt.date) else None


def span(component: Any) -> tuple[times.Moment, times.Moment] | None:  # icalendar components are loosely typed
  """Start and end of a component (RFC 5545: default durations of events; DUE of tasks).

  Args:
    component: An icalendar component.

  Returns:
    Start and end, or None without a DTSTART.
  """
  start = _moment(component, 'DTSTART')
  if start is None:
    return None
  end = _moment(component, 'DUE' if component.name == 'VTODO' else 'DTEND')
  if end is None:
    duration = getattr(component.get('DURATION'), 'dt', None)
    end = start + duration if isinstance(duration, dt.timedelta) else start + DAY if times.is_date(start) and component.name != 'VTODO' else start
  return start, end


def _index_range(calendar: icalendar.Calendar, component: str) -> tuple[dt.datetime | None, dt.datetime | None]:
  # a superset of all instances, for the database query; the exact test runs on the candidates
  if component not in {'VEVENT', 'VFREEBUSY'}:
    return None, None
  starts: list[dt.datetime] = []
  ends: list[dt.datetime] = []
  endless = False
  for item in calendar.walk(component):
    limits = span(item)
    if limits is None:
      return None, None
    margin = max(times.slack(limits[0]), times.slack(limits[1]))
    start, end = times.to_utc(limits[0], dt.UTC), times.to_utc(limits[1], dt.UTC)
    if end < start:
      raise InvalidCalendarError('the end is before the start')
    if start < MIN_DATE:
      raise InvalidCalendarError('the start is too early', 'min-date-time')
    if end > MAX_DATE:
      raise InvalidCalendarError('the end is too late', 'max-date-time')
    starts.append(start - margin)
    ends.append(end + margin)
    for rule in _as_list(item.get('RRULE')):
      _check_density(rule)
      until = _as_list(rule.get('UNTIL'))
      if until and 'COUNT' not in rule:
        ends.append(times.to_utc(until[0], dt.UTC) + (end - start) + times.MAX_OFFSET)
      else:
        endless = True
    endless = endless or item.get('RDATE') is not None
  if endless:
    # an RDATE or an override may also lie before DTSTART
    return (None if any(item.get('RDATE') is not None for item in calendar.walk(component)) else min(starts)), None
  return min(starts), max(ends)


def _check_density(rule: Any) -> None:  # an icalendar vRecur (a dict of lists)
  # expanding a rule walks through its instances from the start, so very dense rules would keep the server busy
  def size(name: str, default: int) -> int:
    return len(_as_list(rule.get(name))) or default

  frequency = str(_as_list(rule.get('FREQ'))[0]).upper()
  interval = int(_as_list(rule.get('INTERVAL') or 1)[0]) or 1
  per_day = {'HOURLY': 24 / interval, 'MINUTELY': 1440 / interval, 'SECONDLY': 86400 / interval}.get(frequency)
  if per_day is None:
    per_day = size('BYHOUR', 1) * size('BYMINUTE', 1) * size('BYSECOND', 1)
  elif frequency == 'HOURLY':
    per_day *= size('BYMINUTE', 1) * size('BYSECOND', 1)
  if per_day > MAX_PER_DAY:
    raise InvalidCalendarError('the recurrence rule is too dense', 'max-instances')


def _bounded(tree: Component, end: dt.datetime) -> Component:
  # an UNTIL shortly after the window keeps endless (or never matching) rules from being followed to the year 9999
  recurrence_days = [prop.value[:8] for component in main_components(tree) if (prop := component.get('RECURRENCE-ID')) is not None]
  last_day = max([_shift(end, DAY * 2).strftime('%Y%m%d'), *recurrence_days])
  result = tree.copy()
  for component in main_components(result):
    start, rule = component.get('DTSTART'), component.get('RRULE')
    if start is None or rule is None or re.search(r'(UNTIL|COUNT)=', rule.value, re.IGNORECASE):
      continue
    value = start.value.strip()
    until = last_day if 'T' not in value else f'{last_day}T235959{"Z" if value.endswith("Z") or start.param("TZID") is not None else ""}'
    rule.value = f'{rule.value.rstrip(";")};UNTIL={until}'
  return result


def _as_list(value: Any) -> list[Any]:  # icalendar returns a single value or a list
  if value is None:
    return []
  return list(value) if isinstance(value, list) else [value]


def validate(text: str, *, max_attendees: int | None = None) -> CalendarObject:
  """Check a calendar object resource before it is stored.

  Args:
    text: The data.
    max_attendees: Largest number of attendees per component.

  Returns:
    The object with what is indexed about it.

  Raises:
    InvalidCalendarError: Naming the violated precondition.
  """
  tree = parse_tree(text)
  component, uid = _check_structure(tree)
  if component not in ALL_COMPONENTS:
    raise InvalidCalendarError(f'{component} cannot be stored', 'supported-calendar-component')
  for item in main_components(tree):
    _check_component(item)
    if max_attendees is not None and len(item.all('ATTENDEE')) > max_attendees:
      raise InvalidCalendarError(f'more than {max_attendees} attendees', 'max-attendees-per-instance')
  _check_timezones(tree)
  first_start, last_end = _index_range(to_icalendar(tree), component)
  return CalendarObject(uid, component, master_of(tree).value('SUMMARY')[:500], first_start, last_end, tree)


@dataclasses.dataclass(frozen=True, slots=True)
class Instance:
  """One occurrence of a component.

  Attributes:
    start: Start in UTC.
    end: End in UTC.
    raw_start: Start as written (date, floating or with timezone).
    raw_end: End as written.
    recurrence_id: Original start of this instance in a recurring set, else None.
    source: The component that describes it (master or override).
  """

  start: dt.datetime
  end: dt.datetime
  raw_start: times.Moment
  raw_end: times.Moment
  recurrence_id: times.Moment | None
  source: Component


def overlaps(start: dt.datetime, end: dt.datetime, window_start: dt.datetime, window_end: dt.datetime) -> bool:
  """RFC 4791 §9.9 overlap test; a zero-length event counts when it starts in the window.

  Args:
    start: Event start.
    end: Event end.
    window_start: Start of the window (inclusive).
    window_end: End of the window (exclusive).

  Returns:
    True if they overlap.
  """
  if start == end:
    return window_start <= start < window_end
  return start < window_end and end > window_start


def is_recurring(tree: Component) -> bool:
  """Whether the object has a recurrence rule, extra dates or overrides.

  Args:
    tree: A VCALENDAR.

  Returns:
    True for recurring objects.
  """
  return any(component.get(name) is not None for component in main_components(tree) for name in ('RRULE', 'RDATE', 'RECURRENCE-ID'))


class TooManyInstancesError(ValueError):
  """The window holds more instances than the server computes."""


def instances(tree: Component, start: dt.datetime, end: dt.datetime, *, timezone: dt.tzinfo = dt.UTC, limit: int = 3000) -> list[Instance]:
  """Every instance of an object with a start that overlaps a window.

  Args:
    tree: A VCALENDAR.
    start: Start of the window (UTC, inclusive).
    end: End of the window (UTC, exclusive).
    timezone: Timezone of dates and floating times.
    limit: Most instances to compute.

  Returns:
    The instances, ordered by start.

  Raises:
    TooManyInstancesError: If there are more than `limit`.
  """
  components = main_components(tree)
  calendar = to_icalendar(_bounded(tree, end))
  if not components:
    return []
  name = components[0].name
  found: list[Instance] = []

  if not is_recurring(tree):
    for source, item in zip(components, calendar.walk(name), strict=True):
      limits = span(item)
      if limits is not None:
        found.append(Instance(times.to_utc(limits[0], timezone), times.to_utc(limits[1], timezone), *limits, None, source))
  else:
    overrides = {
      times.to_utc(recurrence_id, timezone): source
      for source, item in zip(components, calendar.walk(name), strict=True)
      if (recurrence_id := _moment(item, 'RECURRENCE-ID')) is not None
    }
    master = master_of(tree)
    query = recurring_ical_events.of(calendar, components=[name])
    # the library compares floating times and dates loosely, so ask for a little more and test exactly below
    for item in query.between(_shift(start, -times.MAX_OFFSET), _shift(end, times.MAX_OFFSET)):
      limits = span(item)
      recurrence_id = _moment(item, 'RECURRENCE-ID')
      if limits is None or recurrence_id is None:
        continue
      source = overrides.get(times.to_utc(recurrence_id, timezone), master)
      found.append(Instance(times.to_utc(limits[0], timezone), times.to_utc(limits[1], timezone), *limits, recurrence_id, source))
      if len(found) > limit:
        raise TooManyInstancesError(f'more than {limit} instances')
  return sorted((item for item in found if overlaps(item.start, item.end, start, end)), key=lambda item: (item.start, item.end))


def _shift(value: dt.datetime, delta: dt.timedelta) -> dt.datetime:
  try:
    return value + delta
  except OverflowError:
    return value
