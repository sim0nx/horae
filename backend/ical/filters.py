"""Evaluation of CalDAV and CardDAV filters (RFC 4791 §9.7, RFC 6352 §10.5) on content lines."""

import dataclasses
import datetime as dt
import enum
import unicodedata

from backend.ical import calendar as ical
from backend.ical import times
from backend.ical.contentlines import Component, Prop

COLLATIONS = ('i;ascii-casemap', 'i;octet', 'i;unicode-casemap')
_ASCII_LOWER = {upper: upper + 32 for upper in range(ord('A'), ord('Z') + 1)}


class UnsupportedCollationError(ValueError):
  """The requested collation is not one of `COLLATIONS`."""


class MatchType(enum.StrEnum):
  """How a text filter compares (RFC 6352 §10.5.4); CalDAV always uses `contains`.

  Attributes:
    EQUALS: The whole text.
    CONTAINS: A substring.
    STARTS_WITH: A prefix.
    ENDS_WITH: A suffix.
  """

  EQUALS = 'equals'
  CONTAINS = 'contains'
  STARTS_WITH = 'starts-with'
  ENDS_WITH = 'ends-with'


@dataclasses.dataclass(frozen=True, slots=True)
class TimeRange:
  """A window of time.

  Attributes:
    start: Inclusive start (UTC).
    end: Exclusive end (UTC).
  """

  start: dt.datetime
  end: dt.datetime


@dataclasses.dataclass(frozen=True, slots=True)
class TextMatch:
  """A text condition.

  Attributes:
    text: What to look for.
    collation: How characters compare.
    negate: Invert the result.
    match_type: How the text is compared.
  """

  text: str
  collation: str = 'i;ascii-casemap'
  negate: bool = False
  match_type: MatchType = MatchType.CONTAINS

  def matches(self, value: str) -> bool:
    """Apply the condition.

    Args:
      value: The text to test.

    Returns:
      True if it matches.
    """
    needle, haystack = casefold(self.text, self.collation), casefold(value, self.collation)
    match self.match_type:
      case MatchType.EQUALS:
        found = haystack == needle
      case MatchType.CONTAINS:
        found = needle in haystack
      case MatchType.STARTS_WITH:
        found = haystack.startswith(needle)
      case MatchType.ENDS_WITH:
        found = haystack.endswith(needle)
    return found != self.negate


@dataclasses.dataclass(frozen=True, slots=True)
class ParamFilter:
  """A condition on a parameter.

  Attributes:
    name: Upper-case parameter name.
    is_not_defined: The parameter must be absent.
    text_match: Condition on its value; None = it only has to exist.
  """

  name: str
  is_not_defined: bool = False
  text_match: TextMatch | None = None

  def matches(self, prop: Prop) -> bool:
    """Apply the condition to a property.

    Args:
      prop: The property.

    Returns:
      True if it matches.
    """
    values = prop.params.get(self.name)
    if values is None or self.is_not_defined:
      return (values is None) == self.is_not_defined
    return self.text_match is None or any(self.text_match.matches(value) for value in values)


@dataclasses.dataclass(frozen=True, slots=True)
class PropFilter:
  """Conditions on a property; some occurrence of the property must satisfy them.

  Attributes:
    name: Upper-case property name.
    is_not_defined: The property must be absent.
    time_range: Window for date properties.
    text_matches: Text conditions.
    params: Parameter conditions.
    any_of: One condition is enough (CardDAV `test="anyof"`), else all must hold.
    group: vCard property group the property must belong to.
  """

  name: str
  is_not_defined: bool = False
  time_range: TimeRange | None = None
  text_matches: tuple[TextMatch, ...] = ()
  params: tuple[ParamFilter, ...] = ()
  any_of: bool = False
  group: str | None = None

  def matches(self, component: Component) -> bool:
    """Apply the conditions to a component.

    Args:
      component: The component.

    Returns:
      True if it matches.
    """
    props = [prop for prop in component.all(self.name) if self.group is None or (prop.group or '').lower() == self.group.lower()]
    if self.is_not_defined or not props:
      return self.is_not_defined and not props
    return any(self._matches_one(prop) for prop in props)

  def _matches_one(self, prop: Prop) -> bool:
    results = [match.matches(prop.text) for match in self.text_matches]
    results += [param.matches(prop) for param in self.params]
    if self.time_range is not None:
      results.append(_in_range(prop, self.time_range))
    if not results:
      return True
    return any(results) if self.any_of else all(results)


@dataclasses.dataclass(frozen=True, slots=True)
class CompFilter:
  """Conditions on a calendar component.

  Attributes:
    name: Upper-case component name.
    is_not_defined: The component must be absent.
    time_range: Window the component must overlap.
    props: Property conditions.
    children: Conditions on nested components.
  """

  name: str
  is_not_defined: bool = False
  time_range: TimeRange | None = None
  props: tuple[PropFilter, ...] = ()
  children: tuple['CompFilter', ...] = ()


def casefold(value: str, collation: str) -> str:
  """Map text so that equal strings under a collation compare equal.

  Args:
    value: The text.
    collation: One of `COLLATIONS` (`default` means `i;ascii-casemap`).

  Returns:
    The mapped text.

  Raises:
    UnsupportedCollationError: For another collation.
  """
  if collation in {'i;ascii-casemap', 'default'}:
    return value.translate(_ASCII_LOWER)
  if collation == 'i;octet':
    return value
  if collation == 'i;unicode-casemap':
    return unicodedata.normalize('NFKD', value.casefold())
  raise UnsupportedCollationError(collation)


def _in_range(prop: Prop, window: TimeRange) -> bool:
  try:
    moment = _parse_moment(prop.value)
  except ValueError:
    return False
  return window.start <= moment < window.end


def _parse_moment(value: str) -> dt.datetime:
  value = value.strip()
  if len(value) == 8:
    return dt.datetime.strptime(value, '%Y%m%d').replace(tzinfo=dt.UTC)
  return dt.datetime.strptime(value.removesuffix('Z'), '%Y%m%dT%H%M%S').replace(tzinfo=dt.UTC)


def time_ranges(node: CompFilter) -> list[TimeRange]:
  """Every time range of main components in a filter (used to pre-select in the database).

  Args:
    node: The VCALENDAR filter.

  Returns:
    The ranges that every match has to overlap.
  """
  return [child.time_range for child in node.children if child.time_range is not None and not child.is_not_defined and child.name == 'VEVENT']


def _task_in_range(task: Component, window: TimeRange, timezone: dt.tzinfo) -> bool:  # noqa: PLR0911  # one return per row of the table
  # the table of RFC 4791 §9.9 for VTODO
  item = ical.to_icalendar(Component('VCALENDAR', children=[task])).walk('VTODO')[0]

  def instant(name: str) -> dt.datetime | None:
    value = getattr(item.get(name), 'dt', None)
    return times.to_utc(value, timezone) if isinstance(value, dt.date) else None

  start, due = instant('DTSTART'), instant('DUE')
  duration = getattr(item.get('DURATION'), 'dt', None)
  completed, created = instant('COMPLETED'), instant('CREATED')
  if start is not None and isinstance(duration, dt.timedelta):
    return window.start <= start + duration and (window.end > start or window.end >= start + duration)
  if start is not None and due is not None:
    return (window.start < due or window.start <= start) and (window.end > start or window.end >= due)
  if start is not None:
    return window.start <= start < window.end
  if due is not None:
    return window.start < due <= window.end
  if completed is not None and created is not None:
    return (window.start <= created or window.start <= completed) and (window.end >= created or window.end >= completed)
  if completed is not None:
    return window.start <= completed <= window.end
  if created is not None:
    return window.end > created
  return True


def _alarm_in_range(parent: Component, tree: Component, alarm: Component, window: TimeRange, timezone: dt.tzinfo) -> bool:
  item = ical.to_icalendar(Component('VCALENDAR', children=[Component('VEVENT', children=[alarm])])).walk('VALARM')[0]
  trigger = getattr(item.get('TRIGGER'), 'dt', None)
  if isinstance(trigger, dt.datetime):
    offsets = [dt.timedelta()]
  elif isinstance(trigger, dt.timedelta):
    offsets = [trigger]
  else:
    return False
  step = getattr(item.get('DURATION'), 'dt', None)
  if isinstance(step, dt.timedelta):
    offsets = [offsets[0] + step * count for count in range(min(int(item.get('REPEAT', 0)), 100) + 1)]
  if isinstance(trigger, dt.datetime):
    return any(window.start <= times.to_utc(trigger, timezone) + offset < window.end for offset in offsets)
  prop = alarm.get('TRIGGER')
  from_end = prop is not None and (prop.param('RELATED') or '').upper() == 'END'
  margin = max(abs(offset) for offset in offsets)

  def rings(instance: ical.Instance) -> bool:
    return any(window.start <= (instance.end if from_end else instance.start) + offset < window.end for offset in offsets)

  return ical.any_instance(tree, parent, window.start - margin, window.end + margin + ical.DAY, rings, timezone=timezone)


def _availability_in_range(tree: Component, component: Component, window: TimeRange, timezone: dt.tzinfo) -> bool:
  # RFC 7953 §7.2.2: an open start or end reaches the window on that side
  alone = Component(tree.name, tree.props, [*(child for child in tree.children if child.name == 'VTIMEZONE'), component])
  start, end = ical.availability_range(ical.to_icalendar(alone).walk('VAVAILABILITY')[0], timezone=timezone)
  return (start is None or window.end > start) and (end is None or window.start < end)


def _available_in_range(tree: Component, component: Component, window: TimeRange, timezone: dt.tzinfo) -> bool:
  # not defined by RFC 7953: an AVAILABLE matches when one of its instances overlaps, as an event does
  uid = component.value('UID')
  return any(
    ical.instances(series, window.start, window.end, timezone=timezone, limit=1, cut=True)
    for series in ical.available_series(tree)
    if ical.main_components(series)[0].value('UID') == uid
  )


def _children_match(node: CompFilter, component: Component, tree: Component, timezone: dt.tzinfo) -> bool:
  if not all(prop.matches(component) for prop in node.props):
    return False
  return all(_matches(child, component, tree, timezone) for child in node.children)


def _matches(node: CompFilter, parent: Component, tree: Component, timezone: dt.tzinfo) -> bool:
  candidates = [child for child in parent.children if child.name == node.name]
  if node.is_not_defined or not candidates:
    return node.is_not_defined and not candidates
  if node.time_range is not None:
    candidates = _in_window(node, node.time_range, candidates, parent=parent, tree=tree, timezone=timezone)
  return any(_children_match(node, candidate, tree, timezone) for candidate in candidates)


def _in_window(node: CompFilter, window: TimeRange, candidates: list[Component], *, parent: Component, tree: Component, timezone: dt.tzinfo) -> list[Component]:
  if node.name == 'VALARM':
    return [alarm for alarm in candidates if _alarm_in_range(parent, tree, alarm, window, timezone)]
  if node.name == 'VTODO' and not ical.is_recurring(tree):
    return [task for task in candidates if _task_in_range(task, window, timezone)]
  if node.name == 'VAVAILABILITY':
    return [item for item in candidates if _availability_in_range(tree, item, window, timezone)]
  if node.name == 'AVAILABLE':
    return [item for item in candidates if _available_in_range(tree, item, window, timezone)]
  if node.name == 'VFREEBUSY':
    from backend.ical import freebusy  # noqa: PLC0415  # free/busy itself uses the filters' time range

    return [item for item in candidates if any(period.start < window.end and period.end > window.start for period in freebusy.periods_of(item))]
  return [item for item in candidates if ical.any_instance(tree, item, window.start, window.end, lambda _: True, timezone=timezone)]


def matches_calendar(node: CompFilter, tree: Component, timezone: dt.tzinfo) -> bool:
  """Whether a calendar object matches a `CALDAV:filter`.

  Args:
    node: The filter of the VCALENDAR component.
    tree: The calendar object.
    timezone: Timezone of dates and floating times.

  Returns:
    True if it matches.
  """
  if node.name != tree.name or node.is_not_defined:
    return False
  return _children_match(node, tree, tree, timezone)


def matches_card(filters: list[PropFilter], card: Component, *, any_of: bool) -> bool:
  """Whether a vCard matches a `CARDDAV:filter`.

  Args:
    filters: The property filters.
    card: The vCard.
    any_of: One filter is enough (the default of RFC 6352), else all must match.

  Returns:
    True if it matches (always, without filters).
  """
  if not filters:
    return True
  results = (item.matches(card) for item in filters)
  return any(results) if any_of else all(results)
