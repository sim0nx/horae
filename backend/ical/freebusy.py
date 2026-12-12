"""Free/busy time (RFC 4791 §7.10, RFC 5545 §3.6.4)."""

import dataclasses
import datetime as dt
import enum
from collections.abc import Iterable

import icalendar

from backend.ical import calendar as ical
from backend.ical import contentlines, times
from backend.ical.contentlines import Component, Prop

PRODID = '-//horae//CalDAV server//EN'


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
