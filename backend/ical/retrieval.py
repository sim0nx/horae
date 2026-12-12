"""Views on stored calendar objects: partial retrieval, expansion (RFC 4791 §9.6) and hiding private events."""

import dataclasses
import datetime as dt

from backend.ical import calendar as ical
from backend.ical import contentlines, times
from backend.ical.contentlines import Component, Prop
from backend.ical.filters import TimeRange

RECURRENCE_PROPS = ('RRULE', 'RDATE', 'EXDATE', 'EXRULE', 'RECURRENCE-ID')
# what remains of a private event for people who may read the calendar but are not its owner
BUSY_PROPS = frozenset(
  {
    'UID',
    'DTSTAMP',
    'DTSTART',
    'DTEND',
    'DUE',
    'DURATION',
    'RRULE',
    'RDATE',
    'EXDATE',
    'RECURRENCE-ID',
    'TRANSP',
    'STATUS',
    'CLASS',
    'SEQUENCE',
    'CREATED',
    'LAST-MODIFIED',
  }
)
PRIVATE_CLASSES = frozenset({'PRIVATE', 'CONFIDENTIAL'})


@dataclasses.dataclass(frozen=True, slots=True)
class CompSelection:
  """A `CALDAV:comp` element: which parts of a component to return.

  Attributes:
    name: Upper-case component name.
    all_props: Return every property.
    props: Names of the properties to return, and whether to omit their value (`novalue`).
    all_comps: Return every nested component completely.
    comps: Selections for nested components.
  """

  name: str
  all_props: bool = False
  props: tuple[tuple[str, bool], ...] = ()
  all_comps: bool = False
  comps: tuple['CompSelection', ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class DataRequest:
  """A `CALDAV:calendar-data` element of a report.

  Attributes:
    selection: Partial retrieval; None = everything.
    expand: Replace recurring sets by their instances in this window, in UTC.
    limit_recurrence: Leave out overrides that do not matter for this window.
    limit_freebusy: Leave out FREEBUSY periods outside this window.
  """

  selection: CompSelection | None = None
  expand: TimeRange | None = None
  limit_recurrence: TimeRange | None = None
  limit_freebusy: TimeRange | None = None

  @property
  def is_plain(self) -> bool:
    """Whether the stored text is returned unchanged.

    Returns:
      True without any restriction.
    """
    return self == DataRequest()


def _select(component: Component, selection: CompSelection) -> Component:
  wanted = dict(selection.props)
  result = Component(component.name)
  for prop in component.props:
    if selection.all_props:
      result.props.append(prop)
    elif prop.name in wanted:
      result.props.append(Prop(prop.name, '' if wanted[prop.name] else prop.value, prop.params, prop.group))
  if selection.all_comps:
    result.children = component.children
  else:
    by_name = {child.name: child for child in selection.comps}
    result.children = [_select(child, by_name[child.name]) for child in component.children if child.name in by_name]
  return result


def _expanded_value(name: str, value: times.Moment) -> Prop:
  if times.is_date(value):
    return Prop(name, value.strftime('%Y%m%d'), {'VALUE': ['DATE']})
  if isinstance(value, dt.datetime) and value.tzinfo is not None:
    return Prop(name, times.format_utc(value))
  return Prop(name, value.strftime('%Y%m%dT%H%M%S'))  # floating times stay floating


def expand(tree: Component, window: TimeRange, *, timezone: dt.tzinfo, limit: int) -> Component:
  """Replace a recurring set by its instances in a window.

  Args:
    tree: The calendar object.
    window: The window.
    timezone: Timezone of dates and floating times.
    limit: Most instances.

  Returns:
    A calendar without recurrence rules and timezones; date-times are in UTC.
  """
  result = Component('VCALENDAR', list(tree.props))
  recurring = ical.is_recurring(tree)
  for instance in ical.instances(tree, window.start, window.end, timezone=timezone, limit=limit):
    component = instance.source.copy()
    component.remove(*RECURRENCE_PROPS)
    _replace(component, _expanded_value('DTSTART', instance.raw_start))
    for end in ('DTEND', 'DUE'):
      if component.get(end) is not None:
        _replace(component, _expanded_value(end, instance.raw_end))
    if recurring and instance.recurrence_id is not None:
      component.props.append(_expanded_value('RECURRENCE-ID', instance.recurrence_id))
    result.children.append(component)
  return result


def _replace(component: Component, prop: Prop) -> None:
  component.set(prop.name, prop.value, prop.params)


def _limit_recurrence(tree: Component, window: TimeRange, timezone: dt.tzinfo, limit: int) -> Component:
  # keep an override when it, or the original instance it replaces, lies in the window
  kept = {id(instance.source) for instance in ical.instances(tree, window.start, window.end, timezone=timezone, limit=limit)}

  def relevant(component: Component) -> bool:
    prop = component.get('RECURRENCE-ID')
    if prop is None or component.name == 'VTIMEZONE' or id(component) in kept or prop.param('RANGE') is not None:
      return True
    item = ical.to_icalendar(Component('VCALENDAR', children=[component])).walk(component.name)[0]
    original = times.to_utc(item.get('RECURRENCE-ID').dt, timezone)
    return window.start <= original < window.end

  return Component(tree.name, tree.props, [child for child in tree.children if relevant(child)])


def _limit_freebusy(tree: Component, window: TimeRange) -> Component:
  from backend.ical import freebusy  # noqa: PLC0415  # only needed for this rare request

  result = tree.copy()
  for component in result.children:
    if component.name == 'VFREEBUSY':
      component.props = [
        prop
        for prop in component.props
        if prop.name != 'FREEBUSY' or any(item.start < window.end and item.end > window.start for item in freebusy.periods_of(Component('VFREEBUSY', [prop])))
      ]
  return result


def apply(tree: Component, request: DataRequest, *, timezone: dt.tzinfo, limit: int) -> str:
  """The calendar data a report asked for.

  Args:
    tree: The calendar object.
    request: What was asked for.
    timezone: Timezone of dates and floating times.
    limit: Most instances of an expansion.

  Returns:
    The iCalendar text.
  """
  if request.expand is not None:
    tree = expand(tree, request.expand, timezone=timezone, limit=limit)
  elif request.limit_recurrence is not None:
    tree = _limit_recurrence(tree, request.limit_recurrence, timezone, limit)
  if request.limit_freebusy is not None:
    tree = _limit_freebusy(tree, request.limit_freebusy)
  if request.selection is not None:
    tree = _select(tree, request.selection)
  return contentlines.serialize(tree)


def is_private(tree: Component) -> bool:
  """Whether any component is PRIVATE or CONFIDENTIAL.

  Args:
    tree: The calendar object.

  Returns:
    True if details must be hidden from other people.
  """
  return any(component.value('CLASS').strip().upper() in PRIVATE_CLASSES for component in ical.main_components(tree))


def hide_details(tree: Component, summary: str = 'Busy') -> Component:
  """What other people see of a private object: when, but not what.

  Args:
    tree: The calendar object.
    summary: Replaces the summary.

  Returns:
    The reduced object.
  """
  result = Component(tree.name, list(tree.props))
  for component in tree.children:
    if component.name == 'VTIMEZONE':
      result.children.append(component)
    else:
      props = [prop for prop in component.props if prop.name in BUSY_PROPS]
      result.children.append(Component(component.name, [*props, Prop('SUMMARY', contentlines.escape(summary))]))
  return result
