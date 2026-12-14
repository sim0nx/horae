"""Validation of calendar objects (RFC 5545, RFC 4791 §4.1) and recurrence expansion."""

import calendar as calendar_module
import contextlib
import contextvars
import dataclasses
import datetime as dt
import logging
import math
import re
import time
from collections.abc import Callable, Generator, Iterator
from typing import Any

import icalendar
import recurring_ical_events

from backend.ical import contentlines, times
from backend.ical.contentlines import Component

logger = logging.getLogger(__name__)

MAIN_COMPONENTS = ('VEVENT', 'VTODO', 'VJOURNAL')
ALL_COMPONENTS = (*MAIN_COMPONENTS, 'VFREEBUSY', 'VAVAILABILITY')
DAY = dt.timedelta(days=1)
MAX_UID_LENGTH = 1000
MAX_PER_DAY = 288  # every five minutes
# expanding a rule walks through its instances from its start, so a dense series from long ago is expensive on every query
MAX_ZONE_CHANGES = 1000
# seconds one request may spend on calculating instances; the calculation blocks the worker for everybody else
MAX_CALCULATION = 5.0
_budget: contextvars.ContextVar['Budget | None'] = contextvars.ContextVar('calculation', default=None)
MAX_PAST_INSTANCES = 100_000
# instances one walk of a series may pass on the way to a part of a window (about 0.6 s, measured: some 800,000 a
# second). Five times what may be stored, so that a series accepted today can be calculated for years to come
MAX_WALK = 500_000
_WEEKDAYS = ('MO', 'TU', 'WE', 'TH', 'FR', 'SA', 'SU')
_FREQUENCIES = ('YEARLY', 'MONTHLY', 'WEEKLY', 'DAILY', 'HOURLY', 'MINUTELY', 'SECONDLY')
# may be negative, smallest and largest absolute value
_RULE_RANGES = {
  'BYSECOND': (False, 0, 60),
  'BYMINUTE': (False, 0, 59),
  'BYHOUR': (False, 0, 23),
  'BYDAY': (True, 1, 53),
  'BYMONTHDAY': (True, 1, 31),
  'BYYEARDAY': (True, 1, 366),
  'BYWEEKNO': (True, 1, 53),
  'BYMONTH': (False, 1, 12),
  'BYSETPOS': (True, 1, 366),
}
_DAY_FILTERS = ('BYMONTH', 'BYWEEKNO', 'BYYEARDAY', 'BYMONTHDAY', 'BYDAY', 'BYSETPOS')
# a rule without an instance in this time has none at all (29 February falls on every weekday within 40 years)
SEARCH_HORIZON = dt.timedelta(days=366 * 50)
# instances of one series that overlap each other, e.g. every day for more than four years
MAX_OVERLAPPING = 1500
# what somebody may put into the calendars of others by an invitation (a daily meeting for 27 years, 16 instances a day)
MAX_INVITED_PAST = 10_000
MAX_INVITED_PER_DAY = 16
MAX_INVITED_RDATES = 500
MAX_INVITED_BYTES = 128 * 1024  # it is stored twice for every recipient
# RFC 7953 §8: servers MUST limit the complexity of availability data
MAX_AVAILABLE = 100
MIN_DATE = dt.datetime(1900, 1, 1, tzinfo=dt.UTC)
MAX_DATE = dt.datetime(2200, 1, 1, tzinfo=dt.UTC)
_BEGIN = re.compile(r'^BEGIN:', re.IGNORECASE | re.MULTILINE)
# RFC 5545 §3.6.x: at most once per component
SINGLE_PROPS = (
  'UID',
  'DTSTAMP',
  'DTSTART',
  'DTEND',
  'DUE',
  'DURATION',
  'SUMMARY',
  'ORGANIZER',
  'RECURRENCE-ID',
  'SEQUENCE',
  'STATUS',
  'TRANSP',
  'CLASS',
  'RRULE',
)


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
  if (rule := component.get('RRULE')) is not None:
    _check_rule(rule.value)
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


def check_zones(tree: Component) -> None:
  """Refuse timezone definitions that cannot be calculated; the library evaluates their rules on every conversion.

  Args:
    tree: A VCALENDAR.

  Raises:
    InvalidCalendarError: If a rule is not one that a timezone needs (yearly or monthly, one change at a time).
  """
  for zone in tree.children:
    if zone.name != 'VTIMEZONE':
      continue
    if len(zone.children) > MAX_ZONE_CHANGES or sum(len(prop.value) for child in zone.children for prop in child.all('RDATE')) > MAX_ZONE_CHANGES * 20:
      raise InvalidCalendarError('the timezone has too many changes')
    for child in zone.children:
      rules = child.all('RRULE')
      if len(rules) > 1:
        raise InvalidCalendarError('a timezone change has more than one RRULE')
      for prop in rules:
        _check_rule(prop.value)
        if re.search(r'FREQ=(?!YEARLY|MONTHLY)|BY(HOUR|MINUTE|SECOND|SETPOS)=', prop.value, re.IGNORECASE):
          raise InvalidCalendarError('the rule of a timezone is not yearly or monthly')


def to_icalendar(tree: Component) -> icalendar.Calendar:
  """The object for the icalendar library (date arithmetic, recurrence).

  Args:
    tree: A VCALENDAR.

  Returns:
    The calendar.

  Raises:
    InvalidCalendarError: If a value cannot be read.
  """
  check_zones(tree)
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


def _check_rule(text: str) -> None:
  # RFC 5545 §3.3.10. The libraries accept more than that and then fail or, with INTERVAL=0, never come back
  parts: dict[str, str] = {}
  for part in text.strip().strip(';').split(';'):
    name, equals, value = part.partition('=')
    name = name.strip().upper()
    if not equals or not value.strip() or name in parts:
      raise InvalidCalendarError(f'invalid RRULE: {part[:40]}')
    parts[name] = value.strip()
  if parts.get('FREQ', '').upper() not in _FREQUENCIES:
    raise InvalidCalendarError('invalid RRULE: FREQ')
  for name in ('INTERVAL', 'COUNT'):
    if name in parts and not re.fullmatch(r'0*[1-9][0-9]{0,8}', parts[name]):
      raise InvalidCalendarError(f'invalid RRULE: {name} must be a positive number')
  for name, (signed, low, high) in _RULE_RANGES.items():
    for value in parts.get(name, '').split(',') if name in parts else ():
      found = re.fullmatch(r'([+-]?)([0-9]{1,3})(?:MO|TU|WE|TH|FR|SA|SU)' if name == 'BYDAY' else r'([+-]?)([0-9]{1,3})', value.strip().upper())
      if name == 'BYDAY' and value.strip().upper() in _WEEKDAYS:
        continue
      if found is None or (found.group(1) and not signed) or not low <= int(found.group(2)) <= high:
        raise InvalidCalendarError(f'invalid RRULE: {name}={value[:20]}')


def _per_day(rule: Any) -> float:  # an icalendar vRecur (a dict of lists)
  def size(name: str, default: int) -> int:
    return len(_as_list(rule.get(name))) or default

  frequency = str(_as_list(rule.get('FREQ'))[0]).upper()
  interval = int(_as_list(rule.get('INTERVAL') or 1)[0]) or 1
  per_day = {'HOURLY': 24 / interval, 'MINUTELY': 1440 / interval, 'SECONDLY': 86400 / interval}.get(frequency)
  if per_day is None:
    per_day = size('BYHOUR', 1) * size('BYMINUTE', 1) * size('BYSECOND', 1)
  elif frequency == 'HOURLY':
    per_day *= size('BYMINUTE', 1) * size('BYSECOND', 1)
  return per_day


def _check_density(rule: Any) -> None:
  # expanding a rule walks through its instances from the start, so very dense rules would keep the server busy
  if _per_day(rule) > MAX_PER_DAY:
    raise InvalidCalendarError('the recurrence rule is too dense', 'max-instances')


def _past_instances(rule: Any, start: dt.datetime, now: dt.datetime) -> float:
  # the walk from the start of a series to a window costs as much as the instances in between
  until = _as_list(rule.get('UNTIL'))
  last = min(now, times.to_utc(until[0], dt.UTC)) if until else now
  past = _per_day(rule) * max((last - start).days, 0)
  if 'COUNT' in rule and not any(name in rule for name in _DAY_FILTERS):  # a filter may skip most steps, which then do not count
    past = min(past, int(_as_list(rule.get('COUNT'))[0]))
  return past


def _check_history(rule: Any, start: dt.datetime, now: dt.datetime) -> None:
  if _past_instances(rule, start, now) > MAX_PAST_INSTANCES:
    raise InvalidCalendarError('the series starts too far in the past', 'max-instances')


def _check_satisfiable(rule: Any, start: dt.datetime) -> None:
  # e.g. 30 February every day: the library would look for an instance up to the year 9999 on every query. The slower
  # frequencies take too few steps to matter
  frequency = str(_as_list(rule.get('FREQ'))[0]).upper()
  if frequency not in {'DAILY', 'HOURLY', 'MINUTELY', 'SECONDLY'}:
    return
  finer = {'DAILY': ('BYHOUR', 'BYMINUTE', 'BYSECOND'), 'HOURLY': ('BYMINUTE', 'BYSECOND'), 'MINUTELY': ('BYSECOND',)}.get(frequency, ())
  size = math.prod(len(_as_list(rule.get(name))) or 1 for name in finer)
  if (positions := [abs(int(value)) for value in _as_list(rule.get('BYSETPOS'))]) and min(positions) > size:
    raise InvalidCalendarError('the recurrence rule never matches')

  def numbers(name: str) -> set[int]:
    return {int(value) for value in _as_list(rule.get(name))}

  months, month_days, year_days, weeks = numbers('BYMONTH'), numbers('BYMONTHDAY'), numbers('BYYEARDAY'), numbers('BYWEEKNO')
  weekdays = {str(value).upper()[-2:] for value in _as_list(rule.get('BYDAY'))}

  def fits(day: dt.date) -> bool:
    length = calendar_module.monthrange(day.year, day.month)[1]
    year_day, year_length = day.timetuple().tm_yday, 366 if calendar_module.isleap(day.year) else 365
    return (
      (not months or day.month in months)
      and (not month_days or not month_days.isdisjoint({day.day, day.day - length - 1}))
      and (not year_days or not year_days.isdisjoint({year_day, year_day - year_length - 1}))
      and (not weekdays or _WEEKDAYS[day.weekday()] in weekdays)
      and (not weeks or any(number < 0 or abs(day.isocalendar().week - number) <= 1 for number in weeks))  # WKST may shift it by one
    )

  first = start.date()
  if not any(fits(first + DAY * offset) for offset in range(SEARCH_HORIZON.days)):
    raise InvalidCalendarError('the recurrence rule never matches')


def _check_moments(calendar: icalendar.Calendar, component: str) -> None:
  for item in calendar.walk(component):
    for name in ('DTSTART', 'DTEND', 'DUE', 'RECURRENCE-ID'):
      if item.get(name) is not None and _moment(item, name) is None:
        raise InvalidCalendarError(f'{name} is not a date or a time')


def _check_recurrence(calendar: icalendar.Calendar, component: str) -> None:
  now = dt.datetime.now(dt.UTC)
  for item in calendar.walk(component):
    limits = span(item)
    if limits is None:
      continue
    start = times.to_utc(limits[0], dt.UTC)
    for rule in _as_list(item.get('RRULE')):
      if start < MIN_DATE:
        raise InvalidCalendarError('the start is too early', 'min-date-time')
      _check_density(rule)
      _check_history(rule, start, now)
      _check_satisfiable(rule, start)
      if _per_day(rule) * (times.to_utc(limits[1], dt.UTC) - start).days > MAX_OVERLAPPING:
        raise InvalidCalendarError('too many instances take place at the same time', 'max-instances')


def is_costly(tree: Component) -> bool:
  """Whether an invitation would burden the calendar of whoever receives it: they did not choose it, but pay on every query.

  Args:
    tree: A valid VCALENDAR.

  Returns:
    True if it has many more instances than a meeting.
  """
  if len(contentlines.serialize(tree)) > MAX_INVITED_BYTES:
    return True
  now = dt.datetime.now(dt.UTC)
  for item in to_icalendar(tree).walk():
    limits = span(item) if item.name in MAIN_COMPONENTS else None
    if limits is None:
      continue
    start = times.to_utc(limits[0], dt.UTC)
    length = max((times.to_utc(limits[1], dt.UTC) - start).days, 1)
    for rule in _as_list(item.get('RRULE')):
      if _per_day(rule) * length > MAX_INVITED_PER_DAY * 7 or _per_day(rule) > MAX_INVITED_PER_DAY or _past_instances(rule, start, now) > MAX_INVITED_PAST:
        return True
  return sum(len(prop.value.split(',')) for item in main_components(tree) for prop in item.all('RDATE')) > MAX_INVITED_RDATES


def _bounded(tree: Component, end: dt.datetime) -> Component:
  # an UNTIL shortly after the window keeps endless rules from being followed to the year 9999 (`_check_satisfiable` refuses those without a match)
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
  try:
    contentlines.check_characters(text)
  except contentlines.ContentLineError as exc:
    raise InvalidCalendarError(str(exc)) from exc
  tree = parse_tree(text)
  component, uid = _check_structure(tree)
  if component not in ALL_COMPONENTS:
    raise InvalidCalendarError(f'{component} cannot be stored', 'supported-calendar-component')
  for item in main_components(tree):
    _check_component(item)
    if max_attendees is not None and len(item.all('ATTENDEE')) > max_attendees:
      raise InvalidCalendarError(f'more than {max_attendees} attendees', 'max-attendees-per-instance')
  _check_timezones(tree)
  parsed = to_icalendar(tree)
  try:
    _check_moments(parsed, component)
    first_start, last_end = _index_range(parsed, component)
    _check_recurrence(parsed, component)
    if component == 'VAVAILABILITY':
      first_start, last_end = _check_availability(tree, parsed)
  except InvalidCalendarError:
    raise
  except (ArithmeticError, AttributeError, LookupError, TypeError, ValueError) as exc:  # values the libraries read but cannot use
    raise InvalidCalendarError(f'invalid value: {exc}') from exc
  _check_expandable(tree)
  return CalendarObject(uid, component, master_of(tree).value('SUMMARY')[:500], first_start, last_end, tree)


def available_series(tree: Component) -> list[Component]:
  """The AVAILABLE subcomponents of an object, as VCALENDARs of VEVENTs: one per UID, with the object's timezones.

  An AVAILABLE recurs as an event does (RFC 7953 §3.1), so it is checked and calculated as one, with all the limits
  that apply to events.

  Args:
    tree: A VCALENDAR with VAVAILABILITY components.

  Returns:
    One VCALENDAR per series.
  """
  zones = [child for child in tree.children if child.name == 'VTIMEZONE']
  series: dict[str, list[Component]] = {}
  for availability in tree.children:
    if availability.name == 'VAVAILABILITY':
      for child in availability.children:
        if child.name == 'AVAILABLE':
          series.setdefault(child.value('UID'), []).append(Component('VEVENT', child.props, child.children))
  return [Component('VCALENDAR', tree.props, [*zones, *events]) for events in series.values()]


def _check_availability(tree: Component, calendar: icalendar.Calendar) -> tuple[dt.datetime | None, dt.datetime | None]:
  # RFC 7953 §3.1: one VAVAILABILITY (it does not recur) with AVAILABLE subcomponents; returns the index range
  availability = main_components(tree)[0]
  for name in ('RRULE', 'RDATE', 'EXDATE', 'RECURRENCE-ID'):
    if availability.get(name) is not None:
      raise InvalidCalendarError(f'VAVAILABILITY cannot have {name}')
  if availability.get('DURATION') is not None and availability.get('DTSTART') is None:
    raise InvalidCalendarError('VAVAILABILITY has a DURATION but no DTSTART')
  if availability.get('DTEND') is not None and availability.get('DURATION') is not None:
    raise InvalidCalendarError('VAVAILABILITY has both DTEND and DURATION')
  if availability.value('BUSYTYPE').strip().upper() == 'FREE':
    raise InvalidCalendarError('BUSYTYPE cannot be FREE')  # RFC 7953 §3.2
  priority = availability.value('PRIORITY').strip()
  if priority and not (priority.isascii() and priority.isdigit() and int(priority) <= 9):
    raise InvalidCalendarError('PRIORITY must be a number from 0 to 9')
  if (other := next((child.name for child in availability.children if child.name != 'AVAILABLE'), None)) is not None:
    raise InvalidCalendarError(f'VAVAILABILITY cannot contain {other}')
  if len(availability.children) > MAX_AVAILABLE:
    raise InvalidCalendarError(f'at most {MAX_AVAILABLE} AVAILABLE components are allowed')
  for child in availability.children:
    _check_component(child)
    if child.get('DTSTART') is None or not child.value('UID'):
      raise InvalidCalendarError('AVAILABLE needs DTSTART and UID')
    if child.get('DTEND') is not None and child.get('DURATION') is not None:
      raise InvalidCalendarError('AVAILABLE has both DTEND and DURATION')
  item = calendar.walk('VAVAILABILITY')[0]
  for node in (item, *item.walk('AVAILABLE')):
    for name in ('DTSTART', 'DTEND'):
      if node.get(name) is not None and not isinstance(_moment(node, name), dt.datetime):
        raise InvalidCalendarError(f'{name} of {node.name} must be a date with a time')
  for series in available_series(tree):
    _check_structure(series)
    parsed = to_icalendar(series)
    _check_moments(parsed, 'VEVENT')
    _index_range(parsed, 'VEVENT')  # the dates of every series lie within what the server calculates
    _check_recurrence(parsed, 'VEVENT')
    _check_expandable(series)
  return _availability_range(item)


def availability_range(component: Any, *, timezone: dt.tzinfo = dt.UTC) -> tuple[dt.datetime | None, dt.datetime | None]:  # an icalendar component
  """The period a VAVAILABILITY covers in UTC; None for an open start or end (RFC 7953 §3.1).

  Args:
    component: The VAVAILABILITY.
    timezone: Timezone of floating times.

  Returns:
    Start and end.
  """
  start = _moment(component, 'DTSTART')
  end = _moment(component, 'DTEND')
  duration = getattr(component.get('DURATION'), 'dt', None)
  if end is None and start is not None and isinstance(duration, dt.timedelta):
    end = start + duration
  return (times.to_utc(start, timezone) if start is not None else None, times.to_utc(end, timezone) if end is not None else None)


def _availability_range(component: Any) -> tuple[dt.datetime | None, dt.datetime | None]:
  start, end = availability_range(component)
  if start is not None and end is not None and end < start:
    raise InvalidCalendarError('the end is before the start')
  if start is not None and start < MIN_DATE:
    raise InvalidCalendarError('the start is too early', 'min-date-time')
  if end is not None and end > MAX_DATE:
    raise InvalidCalendarError('the end is too late', 'max-date-time')
  # floating times are off by up to a day's offset when indexed as UTC
  margin = times.MAX_OFFSET
  return (start - margin if start is not None else None, end + margin if end is not None else None)


def _check_expandable(tree: Component) -> None:
  # what the libraries cannot calculate must not get into a calendar: it would fail on every later query
  if not is_recurring(tree):
    return
  limits = span(to_icalendar(Component(tree.name, tree.props, [*(child for child in tree.children if child.name == 'VTIMEZONE'), master_of(tree)])).walk()[-1])
  if limits is None:
    return
  start = times.to_utc(limits[0], dt.UTC)
  token = _budget.set(Budget())  # an import of many objects must not run out of time
  try:
    _expand(tree, _shift(start, -DAY), _shift(start, DAY), timezone=dt.UTC, limit=10, cut=True)
  except Exception as exc:  # the libraries raise all kinds of errors
    raise InvalidCalendarError(f'the recurrence cannot be calculated: {exc}') from exc
  finally:
    _budget.reset(token)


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


class _UnwalkableError(Exception):
  """A window reaches so far into a series that the walk to it would cost too much.

  Not a `TooManyInstancesError`: that one fails the whole request, this one leaves the object out (`instances`,
  `any_instance`), so that one stored series cannot make a whole calendar or the free/busy of its owner unusable.
  """


@dataclasses.dataclass(slots=True)
class Budget:
  """Time used for calculating instances, shared by everything one request does.

  Attributes:
    spent: Seconds of processor time.
  """

  spent: float = 0.0


def new_budget() -> None:
  """Start counting again; called at the start of every request, so that requests never share their time."""
  _budget.set(Budget())


def budget() -> Budget:
  """The budget of the current request; created on first use.

  Returns:
    The budget.
  """
  found = _budget.get()
  if found is None:
    found = Budget()
    _budget.set(found)
  return found


@contextlib.contextmanager
def charged() -> Generator[None]:
  """Charge the processor time a block uses to the budget of the request.

  Yields:
    Nothing; the time is charged when the block leaves.
  """
  used = budget()
  clock = time.thread_time()
  try:
    yield
  finally:
    used.spent += time.thread_time() - clock


def instances(tree: Component, start: dt.datetime, end: dt.datetime, *, timezone: dt.tzinfo = dt.UTC, limit: int = 3000, cut: bool = False) -> list[Instance]:
  """Every instance of an object with a start that overlaps a window.

  Args:
    tree: A VCALENDAR.
    start: Start of the window (UTC, inclusive).
    end: End of the window (UTC, exclusive).
    timezone: Timezone of dates and floating times.
    limit: Most instances to compute.
    cut: Return the first ones if there are more, instead of failing.

  Returns:
    The instances, ordered by start.

  Raises:
    TooManyInstancesError: If there are more than `limit`, unless `cut`.
  """
  try:
    return _expand(tree, start, end, timezone=timezone, limit=limit, cut=cut)
  except TooManyInstancesError:
    raise
  except _UnwalkableError:
    logger.warning('a series is left out: the window reaches too far into it (UID %r)', _uid(tree))
    return []
  except Exception:
    # stored before a check existed: leave it out, so that one broken object does not make the whole calendar unusable
    logger.exception('cannot calculate the instances of a stored object')
    return []


def _uid(tree: Component) -> str:
  # for the log: the UID names the object without its private details
  return next((component.value('UID') for component in main_components(tree)), '?')


def _expand(tree: Component, start: dt.datetime, end: dt.datetime, *, timezone: dt.tzinfo, limit: int, cut: bool) -> list[Instance]:
  found: list[Instance] = []
  for item in _walk(tree, start, end, timezone=timezone):
    if len(found) >= limit:
      if cut:
        break
      raise TooManyInstancesError(f'more than {limit} instances')
    found.append(item)
  return sorted(found, key=lambda item: (item.start, item.end))


def _steps(start: dt.datetime, end: dt.datetime, first: dt.datetime) -> Iterator[tuple[dt.datetime, dt.datetime]]:
  # growing parts of a window: the library calculates a part completely, however many instances that are. A series has at
  # most RDATEs and overrides before its first instance, so that is one part
  position = start
  if start < first < end:
    yield start, first
    position = first
  step = DAY
  while position < end:
    following = min(_shift(position, step), end)
    yield position, following
    position, step = following, step * 2


def _walk(tree: Component, start: dt.datetime, end: dt.datetime, *, timezone: dt.tzinfo) -> Iterator[Instance]:
  """The instances that overlap a window, calculated bit by bit while they are consumed.

  Args:
    tree: A VCALENDAR.
    start: Start of the window (UTC, inclusive).
    end: End of the window (UTC, exclusive).
    timezone: Timezone of dates and floating times.

  Yields:
    Each instance once.

  Raises:
    TooManyInstancesError: If the request has used up its time for calculations.
    _UnwalkableError: If the window reaches too far into a series to be calculated.
  """
  components = main_components(tree)
  if not components:
    return
  calendar = to_icalendar(_bounded(tree, end))
  name = components[0].name
  if not is_recurring(tree):
    for source, item in zip(components, calendar.walk(name), strict=True):
      limits = span(item)
      if limits is not None:
        instance = Instance(times.to_utc(limits[0], timezone), times.to_utc(limits[1], timezone), *limits, None, source)
        if overlaps(instance.start, instance.end, start, end):
          yield instance
    return

  overrides = {
    times.to_utc(recurrence_id, timezone): source
    for source, item in zip(components, calendar.walk(name), strict=True)
    if (recurrence_id := _moment(item, 'RECURRENCE-ID')) is not None
  }
  master = master_of(tree)
  # the start of every series and its rules: the library walks a series from its start to the window, however far
  # that reaches, and one walk cannot be interrupted (its lazy APIs walk the whole start again for every span)
  starts: list[dt.datetime] = []
  walks: list[tuple[dt.datetime, Any]] = []
  for item in calendar.walk(name):
    if (limits := span(item)) is None:
      continue
    begin = times.to_utc(limits[0], timezone)
    starts.append(begin)
    walks.extend((begin, rule) for rule in _as_list(item.get('RRULE')))
  query = recurring_ical_events.of(calendar, components=[name])
  seen: set[tuple[dt.datetime, dt.datetime]] = set()
  time_used = budget()
  for begin, until in _steps(start, end, min(starts, default=start)):
    if time_used.spent > MAX_CALCULATION:
      raise TooManyInstancesError('the request needs too much time to calculate recurring events')
    # the walk of this part costs as many steps as there are instances from the start of the series to its end
    # (estimated as `_check_history` does when storing); more than allowed: refuse before walking, not after
    if sum(_past_instances(rule, from_start, until) for from_start, rule in walks) > MAX_WALK:
      raise _UnwalkableError('the window reaches too far into the series')
    clock = time.thread_time()
    # the library compares floating times and dates loosely, so ask for a little more and test exactly below
    part = query.between(_shift(begin, -times.MAX_OFFSET), _shift(until, times.MAX_OFFSET))
    time_used.spent += time.thread_time() - clock
    for item in part:
      limits, recurrence_id = span(item), _moment(item, 'RECURRENCE-ID')
      if limits is None or recurrence_id is None:
        continue
      source = overrides.get(times.to_utc(recurrence_id, timezone), master)
      instance = Instance(times.to_utc(limits[0], timezone), times.to_utc(limits[1], timezone), *limits, recurrence_id, source)
      key = (times.to_utc(recurrence_id, timezone), instance.start)
      if key not in seen and overlaps(instance.start, instance.end, start, end):
        seen.add(key)
        yield instance


def any_instance(
  tree: Component, source: Component, start: dt.datetime, end: dt.datetime, wanted: Callable[[Instance], bool], *, timezone: dt.tzinfo = dt.UTC
) -> bool:
  """Whether a component has a wanted instance in a window, however long the window is.

  Clients ask for everything from today on, which is endless for most series. So the window is searched in growing steps,
  only until something is found.

  Args:
    tree: The object.
    source: One of its main components: the series or an override.
    start: Start of the window (UTC, inclusive).
    end: End of the window (UTC, exclusive).
    wanted: The condition.
    timezone: Timezone of dates and floating times.

  Returns:
    True if there is one.
  """
  if source.get('RECURRENCE-ID') is not None or not is_recurring(tree):
    single = source.copy()
    single.remove('RECURRENCE-ID', 'RRULE', 'RDATE', 'EXDATE')
    alone = Component(tree.name, tree.props, [*(child for child in tree.children if child.name == 'VTIMEZONE'), single])
    return any(wanted(item) for item in instances(alone, start, end, timezone=timezone))
  limits = span(to_icalendar(Component(tree.name, tree.props, [*(child for child in tree.children if child.name == 'VTIMEZONE'), source])).walk(source.name)[0])
  if limits is None:
    return False
  end = min(end, _shift(max(start, times.to_utc(limits[0], timezone)), SEARCH_HORIZON))
  try:
    return any(item.source is source and wanted(item) for item in _walk(tree, start, end, timezone=timezone))
  except TooManyInstancesError:
    raise
  except _UnwalkableError:
    logger.warning('a series is left out: the window reaches too far into it (UID %r)', _uid(tree))
    return False
  except Exception:
    logger.exception('cannot calculate the instances of a stored object')  # see `instances`
    return False


def _shift(value: dt.datetime, delta: dt.timedelta) -> dt.datetime:
  try:
    return value + delta
  except OverflowError:
    return value
