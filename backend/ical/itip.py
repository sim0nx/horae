"""Scheduling objects (RFC 6638) and iTIP messages (RFC 5546): pure functions on content-line trees."""

import datetime as dt
import enum

from backend.ical import calendar as ical
from backend.ical import contentlines, times
from backend.ical.contentlines import Component, Prop
from backend.ical.freebusy import PRODID

NEEDS_ACTION = 'NEEDS-ACTION'
# a change of one of these asks everybody for a new answer (RFC 6638 §3.2.8)
TIME_PROPS = ('DTSTART', 'DTEND', 'DURATION', 'DUE', 'RRULE', 'RDATE', 'EXDATE')
# what an attendee must not change in the own copy (RFC 6638 §3.2.2.1 lists what may be changed)
ORGANIZER_PROPS = ('DTSTART', 'DTEND', 'DURATION', 'DUE', 'RRULE', 'ORGANIZER')
SCHEDULING_PARAMS = ('SCHEDULE-STATUS', 'SCHEDULE-FORCE-SEND', 'SCHEDULE-AGENT')
# differences in these do not make a new invitation
VOLATILE_PROPS = frozenset({'DTSTAMP', 'CREATED', 'LAST-MODIFIED', 'SEQUENCE'})


class Role(enum.StrEnum):
  """The calendar owner's part in an object.

  Attributes:
    NONE: No scheduling.
    ORGANIZER: Sends invitations.
    ATTENDEE: Answers them.
  """

  NONE = 'none'
  ORGANIZER = 'organizer'
  ATTENDEE = 'attendee'


def normalize_address(value: str) -> str:
  """Comparable form of a calendar user address.

  Args:
    value: E.g. `MAILTO:Alice@example.org`.

  Returns:
    E.g. `mailto:alice@example.org`.
  """
  return value.strip().lower()


def organizers(tree: Component) -> set[str]:
  """The organizer addresses of all components ('' for components without one).

  Args:
    tree: A VCALENDAR.

  Returns:
    The addresses; a valid scheduling object has exactly one.
  """
  return {normalize_address(prop.value) if (prop := item.get('ORGANIZER')) is not None else '' for item in ical.main_components(tree)}


def attendee(component: Component, address: str) -> Prop | None:
  """An attendee of a component.

  Args:
    component: The component.
    address: Normalised address.

  Returns:
    The ATTENDEE property.
  """
  return next((prop for prop in component.all('ATTENDEE') if normalize_address(prop.value) == address), None)


def _server_handles(prop: Prop | None) -> bool:
  return prop is not None and (prop.param('SCHEDULE-AGENT') or 'SERVER').upper() == 'SERVER'


def attendees(tree: Component) -> list[str]:
  """Attendees the server sends messages to (not the organizer, not `SCHEDULE-AGENT=CLIENT|NONE`).

  Args:
    tree: A VCALENDAR.

  Returns:
    Normalised addresses, without duplicates.
  """
  found = [normalize_address(prop.value) for item in ical.main_components(tree) for prop in item.all('ATTENDEE') if _server_handles(prop)]
  own = organizers(tree)
  return [address for address in dict.fromkeys(found) if address not in own]


def role_of(tree: Component | None, address: str) -> Role:
  """The part an address plays in an object.

  Args:
    tree: A VCALENDAR, or None.
    address: Normalised address of the calendar owner.

  Returns:
    The role.
  """
  if tree is None:
    return Role.NONE
  items = ical.main_components(tree)
  organizer = next((prop for item in items if (prop := item.get('ORGANIZER')) is not None), None)
  if organizer is None:
    return Role.NONE
  if normalize_address(organizer.value) == address:
    return Role.ORGANIZER if attendees(tree) else Role.NONE
  if _server_handles(organizer) and any(attendee(item, address) is not None for item in items):
    return Role.ATTENDEE
  return Role.NONE


def recurrence_key(component: Component) -> str:
  """Identifies a component within its object.

  Args:
    component: The component.

  Returns:
    The RECURRENCE-ID value, '' for the master.
  """
  prop = component.get('RECURRENCE-ID')
  return prop.value.strip() if prop is not None else ''


def by_recurrence(tree: Component | None) -> dict[str, Component]:
  """Main components by `recurrence_key`.

  Args:
    tree: A VCALENDAR, or None.

  Returns:
    The components.
  """
  return {recurrence_key(item): item for item in ical.main_components(tree)} if tree is not None else {}


def _values(component: Component, *names: str) -> list[str]:
  return [f'{prop.name};{prop.param("TZID") or ""}:{prop.value.strip()}' for name in names for prop in component.all(name)]


def reset_answers(tree: Component, old: Component | None) -> None:
  """Ask for new answers where the time of an event changed.

  Args:
    tree: The new object, changed in place.
    old: The object before.
  """
  before = by_recurrence(old)
  own = organizers(tree)
  for key, component in by_recurrence(tree).items():
    previous = before.get(key)
    if previous is None or _values(previous, *TIME_PROPS) == _values(component, *TIME_PROPS):
      continue
    for prop in component.all('ATTENDEE'):
      if normalize_address(prop.value) not in own:
        prop.params['PARTSTAT'] = [NEEDS_ACTION]


def view_for(tree: Component, address: str) -> Component | None:
  """What an attendee gets to see: the components that invite them, without the organizer's private parts.

  Args:
    tree: The organizer's object.
    address: The attendee.

  Returns:
    A new VCALENDAR, or None if the attendee is not invited at all.
  """
  result = Component('VCALENDAR', [prop for prop in tree.props if prop.name != 'METHOD'])
  master: Component | None = None
  uninvited: list[Prop] = []
  for original in tree.children:  # only what the attendee gets is copied: this runs for every one of them
    if original.name == 'VTIMEZONE':
      result.children.append(original)
      continue
    if attendee(original, address) is None:
      if (recurrence_id := original.get('RECURRENCE-ID')) is not None:
        uninvited.append(recurrence_id)
      continue
    child = original.copy()
    child.children = [item for item in child.children if item.name != 'VALARM']
    for prop in [*child.all('ATTENDEE'), *child.all('ORGANIZER')]:
      for name in SCHEDULING_PARAMS:
        prop.params.pop(name, None)
    if child.get('RECURRENCE-ID') is None:
      master = child
    result.children.append(child)
  if not ical.main_components(result):
    return None
  if master is not None:  # instances the attendee is not invited to do not take place for them
    master.props += [Prop('EXDATE', prop.value, {name: value for name, value in prop.params.items() if name != 'RANGE'}) for prop in uninvited]
  return result


def fingerprint(view: Component | None) -> str:
  """Comparable text of an attendee's view; equal fingerprints need no new message.

  Args:
    view: Result of `view_for`.

  Returns:
    The text, '' for None.
  """
  if view is None:
    return ''
  result = view.copy()
  for component in ical.main_components(result):
    component.props = [prop for prop in component.props if prop.name not in VOLATILE_PROPS]
    for prop in component.all('ATTENDEE'):
      prop.params.pop('PARTSTAT', None)
      prop.params.pop('RSVP', None)
  return contentlines.serialize(result)


def message(view: Component, method: str, now: dt.datetime) -> Component:
  """An iTIP message.

  Args:
    view: The components to send.
    method: REQUEST, REPLY or CANCEL.
    now: DTSTAMP.

  Returns:
    A new VCALENDAR with a METHOD.
  """
  result = view.copy()
  result.remove('METHOD', 'PRODID')
  result.props += [Prop('PRODID', PRODID), Prop('METHOD', method)]
  for component in ical.main_components(result):
    component.set('DTSTAMP', times.format_utc(now))
    if method == 'CANCEL':
      component.set('STATUS', 'CANCELLED')
  return result


def merge_request(view: Component, existing: Component | None) -> Component:
  """The attendee's object after an invitation: the organizer's data with the attendee's own alarms and transparency.

  Args:
    view: The components of the invitation.
    existing: The attendee's object before.

  Returns:
    The new object.
  """
  result = view.copy()
  before = by_recurrence(existing)
  for key, component in by_recurrence(result).items():
    previous = before.get(key, before.get(''))
    if previous is None:
      continue
    component.children += [item.copy() for item in previous.children if item.name == 'VALARM']
    if (transparency := previous.get('TRANSP')) is not None:
      component.set('TRANSP', transparency.value, transparency.params)
  return result


def cancel(tree: Component, keys: set[str] | None = None) -> None:
  """Mark components as cancelled.

  Args:
    tree: The attendee's object, changed in place.
    keys: Only these `recurrence_key`s; None = all.
  """
  for key, component in by_recurrence(tree).items():
    if keys is None or key in keys:
      component.set('STATUS', 'CANCELLED')


def answers(tree: Component | None, address: str) -> dict[str, str]:
  """An attendee's participation status per component.

  Args:
    tree: A VCALENDAR, or None.
    address: The attendee.

  Returns:
    PARTSTAT by `recurrence_key`.
  """
  return {
    key: (prop.param('PARTSTAT') or NEEDS_ACTION).upper()
    for key, component in by_recurrence(tree).items()
    if (prop := attendee(component, address)) is not None
  }


def changed_answers(new: Component, old: Component | None, address: str) -> dict[str, str]:
  """Answers the organizer has to hear about.

  Args:
    new: The attendee's new object.
    old: The attendee's object before.
    address: The attendee.

  Returns:
    Changed PARTSTAT by `recurrence_key`.
  """
  before = answers(old, address)
  default = before.get('', NEEDS_ACTION)
  return {key: status for key, status in answers(new, address).items() if status != before.get(key, default)}


def forbidden_change(new: Component, old: Component) -> str | None:
  """What an attendee changed although only the organizer may.

  Args:
    new: The attendee's new object.
    old: The attendee's object before.

  Returns:
    The property name, or None if the change is allowed.
  """
  before = by_recurrence(old)
  for key, component in by_recurrence(new).items():
    previous = before.get(key)
    if previous is None:
      continue
    for name in ORGANIZER_PROPS:
      if [prop.value.strip().lower() for prop in previous.all(name)] != [prop.value.strip().lower() for prop in component.all(name)]:
        return name
    if {normalize_address(prop.value) for prop in previous.all('ATTENDEE')} != {normalize_address(prop.value) for prop in component.all('ATTENDEE')}:
      return 'ATTENDEE'
  return None


def reply(tree: Component, address: str, status: dict[str, str], now: dt.datetime) -> Component:
  """A REPLY of one attendee.

  Args:
    tree: The attendee's object.
    address: The attendee.
    status: PARTSTAT by `recurrence_key`.
    now: DTSTAMP.

  Returns:
    The message.
  """
  result = Component('VCALENDAR', [Prop('VERSION', '2.0'), Prop('PRODID', PRODID), Prop('METHOD', 'REPLY')])
  result.children = [child for child in tree.children if child.name == 'VTIMEZONE']
  kept = ('UID', 'SEQUENCE', 'RECURRENCE-ID', 'DTSTART', 'DTEND', 'DURATION', 'SUMMARY', 'ORGANIZER')
  for key, component in by_recurrence(tree).items():
    own = attendee(component, address)
    if key not in status or own is None:
      continue
    params = {name: value for name, value in own.params.items() if name not in {*SCHEDULING_PARAMS, 'RSVP'}}
    params['PARTSTAT'] = [status[key]]
    props = [prop for prop in component.copy().props if prop.name in kept]
    result.children.append(Component(component.name, [Prop('DTSTAMP', times.format_utc(now)), *props, Prop('ATTENDEE', own.value, params)]))
  return result


def takes_place(tree: Component, key: str) -> bool:
  """Whether a series has an instance with a certain original start.

  Args:
    tree: The VCALENDAR.
    key: `recurrence_key` of the instance.

  Returns:
    False for any other date: an attendee must not add instances to a meeting by answering for them.
  """
  try:
    moment = dt.datetime.strptime(key.removesuffix('Z'), '%Y%m%d' if len(key) == 8 else '%Y%m%dT%H%M%S').replace(tzinfo=dt.UTC)
    window = moment - dt.timedelta(days=2), moment + dt.timedelta(days=2)
  except (ValueError, OverflowError):
    return False

  def written(value: times.Moment) -> str:
    if not isinstance(value, dt.datetime):
      return value.strftime('%Y%m%d')
    return times.format_utc(value) if key.endswith('Z') and value.tzinfo is not None else value.strftime('%Y%m%dT%H%M%S')

  return any(item.recurrence_id is not None and written(item.recurrence_id) == key for item in ical.instances(tree, *window))


def apply_reply(tree: Component, address: str, status: dict[str, str]) -> bool:
  """Enter an attendee's answers into the organizer's object.

  Args:
    tree: The organizer's object, changed in place.
    address: The attendee.
    status: PARTSTAT by `recurrence_key`.

  Returns:
    False if nothing matched (the attendee is not invited any more).
  """
  applied = False
  for key, value in status.items():
    components = by_recurrence(tree)
    component = components.get(key)
    if component is None and (master := components.get('')) is not None and takes_place(tree, key):
      component = new_override(tree, master, key)
    own = attendee(component, address) if component is not None else None
    if own is None:
      continue
    own.params['PARTSTAT'] = [value]
    own.params['SCHEDULE-STATUS'] = ['2.0']
    own.params.pop('RSVP', None)
    applied = True
  return applied


def new_override(tree: Component, master: Component, key: str) -> Component | None:
  """Add an override for one instance of a series, as it is needed to change or answer only that instance.

  Args:
    tree: The VCALENDAR, changed in place.
    master: Its master component.
    key: `recurrence_key` of the instance.

  Returns:
    The override, None if the key has not the form of the start.
  """
  start = master.get('DTSTART')
  if start is None or len(start.value.strip()) != len(key):
    return None
  override = master.copy()
  override.remove('RRULE', 'RDATE', 'EXDATE', 'EXRULE')
  end = master.get('DTEND')
  if end is not None:
    override.set('DTEND', _shifted(start.value.strip(), end.value.strip(), key), dict(end.params))
  override.set('DTSTART', key, dict(start.params))
  override.props.append(Prop('RECURRENCE-ID', key, dict(start.params)))
  tree.children.append(override)
  return override


def _shifted(start: str, end: str, moved: str) -> str:
  # wall-clock arithmetic: start and end have the same form as the instance's start
  pattern = '%Y%m%d' if len(start) == 8 else '%Y%m%dT%H%M%S'
  utc = 'Z' if end.endswith('Z') else ''

  def read(value: str) -> dt.datetime:
    return dt.datetime.strptime(value.removesuffix('Z'), pattern)  # noqa: DTZ007  # only differences matter

  return (read(moved) + (read(end) - read(start))).strftime(pattern) + utc
