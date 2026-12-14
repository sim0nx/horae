"""Free/busy time (RFC 4791 §7.10, RFC 5545 §3.6.4) and calendar availability (RFC 7953)."""

import dataclasses
import datetime as dt
import enum
import logging
from collections.abc import Iterable

import icalendar

from backend.ical import calendar as ical
from backend.ical import contentlines, times
from backend.ical.contentlines import Component, Prop

PRODID = '-//horae//CalDAV server//EN'

logger = logging.getLogger(__name__)


class BusyType(enum.StrEnum):
  """FBTYPE values (RFC 5545 §3.2.9).

  Attributes:
    BUSY: Booked.
    TENTATIVE: Tentatively booked.
    UNAVAILABLE: Not available.
  """

  BUSY = 'BUSY'
  TENTATIVE = 'BUSY-TENTATIVE'
  UNAVAILABLE = 'BUSY-UNAVAILABLE'


@dataclasses.dataclass(frozen=True, slots=True, order=True)
class Period:
  """Busy time.

  Attributes:
    start: Start (UTC).
    end: End (UTC).
    busy: Kind of busy time.
  """

  start: dt.datetime
  end: dt.datetime
  busy: BusyType = BusyType.BUSY


def periods_of(component: Component) -> list[Period]:
  """Busy periods of a stored VFREEBUSY.

  Args:
    component: The VFREEBUSY.

  Returns:
    Its periods (unreadable ones are skipped).
  """
  result = []
  for prop in component.all('FREEBUSY'):
    kind = (prop.param('FBTYPE') or 'BUSY').upper()
    if kind == 'FREE':
      continue
    busy = next((item for item in BusyType if item.value == kind), BusyType.BUSY)
    for text in prop.value.split(','):
      first, _, second = text.strip().partition('/')
      try:
        start = times.parse_utc(first)
        end = start + icalendar.vDuration.from_ical(second) if second.startswith(('P', '+P')) else times.parse_utc(second)
      except ValueError:
        continue
      result.append(Period(start, end, busy))
  return result


def busy_periods(
  trees: Iterable[Component],
  start: dt.datetime,
  end: dt.datetime,
  *,
  timezone: dt.tzinfo = dt.UTC,
  address: str | None = None,
  exclude_uid: str | None = None,
  limit: int = 3000,
) -> list[Period]:
  """Busy time of calendar objects in a window.

  Args:
    trees: The calendar objects.
    start: Start of the window.
    end: End of the window.
    timezone: Timezone of dates and floating times.
    address: Calendar user address of the owner; events the owner declined do not count.
    exclude_uid: An event to leave out (the one being rescheduled).
    limit: Most instances per object.

  Returns:
    The periods, clipped to the window, not merged.
  """
  result = []
  for tree in trees:
    for component in tree.children:
      if component.name == 'VFREEBUSY':
        result += [period for period in periods_of(component) if period.start < end and period.end > start]
    if not any(component.name == 'VEVENT' and component.value('UID') != exclude_uid for component in tree.children):
      continue
    for instance in ical.instances(tree, start, end, timezone=timezone, limit=limit):
      busy = _busy_type(instance.source, address)
      if busy is not None and instance.start < instance.end:
        result.append(Period(instance.start, instance.end, busy))
  return [Period(max(period.start, start), min(period.end, end), period.busy) for period in result]


def _busy_type(event: Component, address: str | None) -> BusyType | None:
  if event.value('TRANSP').strip().upper() == 'TRANSPARENT':
    return None
  status = event.value('STATUS').strip().upper()
  if status == 'CANCELLED':
    return None
  partstat = ''
  if address is not None:
    partstat = next((prop.param('PARTSTAT') or '' for prop in event.all('ATTENDEE') if prop.value.strip().lower() == address), '').upper()
  if partstat == 'DECLINED':
    return None
  return BusyType.TENTATIVE if 'TENTATIVE' in {status, partstat} else BusyType.BUSY


# RFC 7953 §4: where components of one priority overlap, BUSY > BUSY-UNAVAILABLE > BUSY-TENTATIVE
_STRENGTH = {BusyType.TENTATIVE: 0, BusyType.UNAVAILABLE: 1, BusyType.BUSY: 2}


@dataclasses.dataclass(slots=True)
class _Segment:
  start: dt.datetime
  end: dt.datetime
  busy: BusyType | None  # None: free
  level: int  # the priority level that painted it last; -1 for the initial free time


def _paint(segments: list[_Segment], start: dt.datetime, end: dt.datetime, busy: BusyType | None, level: int) -> list[_Segment]:
  # what a level paints replaces what lower levels painted; within one level the stronger busy type stays
  result: list[_Segment] = []
  for segment in segments:
    if segment.end <= start or segment.start >= end:
      result.append(segment)
      continue
    if segment.start < start:
      result.append(_Segment(segment.start, start, segment.busy, segment.level))
    keep = busy is not None and segment.level == level and segment.busy is not None and _STRENGTH[segment.busy] >= _STRENGTH[busy]
    result.append(_Segment(max(segment.start, start), min(segment.end, end), segment.busy if keep else busy, level))
    if segment.end > end:
      result.append(_Segment(end, segment.end, segment.busy, segment.level))
  return result


def _busy_type_of(availability: Component) -> BusyType:
  value = availability.value('BUSYTYPE').strip().upper() or BusyType.UNAVAILABLE.value  # RFC 7953 §3.2
  # an unknown type counts as BUSY, as an unknown FBTYPE does (RFC 5545 §3.2.9)
  return next((item for item in BusyType if item.value == value), BusyType.BUSY)


def _level_of(availability: Component) -> int:
  # RFC 7953 §4: 1 is the highest priority, 9 the lowest, 0 or none below 9; returned in the order of application
  text = availability.value('PRIORITY').strip()
  number = int(text) if text.isascii() and text.isdigit() and int(text) <= 9 else 0
  return 10 - number if number else 0


@dataclasses.dataclass(frozen=True, slots=True)
class _Availability:
  busy: BusyType
  level: int
  start: dt.datetime
  end: dt.datetime
  series: list[Component]


def _availabilities(tree: Component, start: dt.datetime, end: dt.datetime, timezone: dt.tzinfo) -> list[_Availability]:
  found = []
  for component in tree.children:
    if component.name != 'VAVAILABILITY':
      continue
    alone = Component(tree.name, tree.props, [*(child for child in tree.children if child.name == 'VTIMEZONE'), component])
    own_start, own_end = ical.availability_range(ical.to_icalendar(alone).walk('VAVAILABILITY')[0], timezone=timezone)
    first, last = max(start, own_start or start), min(end, own_end or end)
    if first < last:
      found.append(_Availability(_busy_type_of(component), _level_of(component), first, last, ical.available_series(alone)))
  return found


def availability_periods(trees: Iterable[Component], start: dt.datetime, end: dt.datetime, *, timezone: dt.tzinfo = dt.UTC, limit: int = 3000) -> list[Period]:
  """Busy time that availability marks in a window (RFC 7953 §5); events are laid on top by the caller.

  Levels from the lowest priority to the highest: every component of a level marks its period busy, then the AVAILABLE
  time of the level's components is free again; each level paints over all below it. The RFC leaves busy against
  free within one level open; busy first, then free, follows the order of its §5.

  Args:
    trees: Calendar objects with VAVAILABILITY components (others are ignored).
    start: Start of the window.
    end: End of the window.
    timezone: Timezone of floating times.
    limit: Most instances per AVAILABLE series.

  Returns:
    The busy periods, not merged.
  """
  components: list[_Availability] = []
  for tree in trees:
    try:
      components += _availabilities(tree, start, end, timezone)
    except ical.InvalidCalendarError:
      logger.warning('cannot read a stored availability (UID %r)', ical.master_of(tree).value('UID'))  # stored before a check existed
  segments = [_Segment(start, end, None, -1)]
  for level in sorted({item.level for item in components}):
    current = [item for item in components if item.level == level]
    for item in current:
      segments = _paint(segments, item.start, item.end, item.busy, level)
    for item in current:
      for series in item.series:
        for instance in ical.instances(series, item.start, item.end, timezone=timezone, limit=limit):
          first, last = max(instance.start, item.start), min(instance.end, item.end)
          if first < last:
            segments = _paint(segments, first, last, None, level)
  return [Period(segment.start, segment.end, segment.busy) for segment in segments if segment.busy is not None]


def merge(periods: Iterable[Period]) -> list[Period]:
  """Join overlapping and adjacent periods of the same kind.

  Args:
    periods: The periods.

  Returns:
    Ordered, disjoint (per kind) periods.
  """
  result: list[Period] = []
  for kind in BusyType:
    merged: list[Period] = []
    for period in sorted(item for item in periods if item.busy == kind):
      if merged and period.start <= merged[-1].end:
        merged[-1] = Period(merged[-1].start, max(merged[-1].end, period.end), kind)
      else:
        merged.append(period)
    result += merged
  return sorted(result)


def to_vcalendar(
  periods: Iterable[Period], start: dt.datetime, end: dt.datetime, *, now: dt.datetime, props: Iterable[Prop] = (), method: str | None = None
) -> str:
  """A VCALENDAR with one VFREEBUSY.

  Args:
    periods: Busy periods (merged here).
    start: Start of the window.
    end: End of the window.
    now: DTSTAMP.
    props: Extra properties (UID, ORGANIZER, ATTENDEE of a scheduling reply).
    method: iTIP method.

  Returns:
    The object.
  """
  free_busy = Component(
    'VFREEBUSY',
    [Prop('DTSTAMP', times.format_utc(now)), Prop('DTSTART', times.format_utc(start)), Prop('DTEND', times.format_utc(end)), *props],
  )
  merged = merge(periods)
  for kind in BusyType:
    values = [f'{times.format_utc(period.start)}/{times.format_utc(period.end)}' for period in merged if period.busy == kind]
    if values:
      free_busy.props.append(Prop('FREEBUSY', ','.join(values), {'FBTYPE': [kind.value]} if kind != BusyType.BUSY else {}))
  header = [Prop('VERSION', '2.0'), Prop('PRODID', PRODID)]
  if method is not None:
    header.append(Prop('METHOD', method))
  return contentlines.serialize(Component('VCALENDAR', header, [free_busy]))
