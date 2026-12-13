"""Events for the calendar view: iCalendar objects as plain fields, changed without losing what the UI does not know.

Every change goes through `scheduling.save`, so the web UI and DAV clients follow the same rules.
"""

import dataclasses
import datetime as dt
import enum
import re
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from backend.dav.errors import DavError
from backend.dav.privileges import Privilege
from backend.db.base import utcnow
from backend.db.models import Collection, CollectionKind, DavPrincipal, DavPrincipalKind, Item
from backend.ical import calendar as ical
from backend.ical import contentlines, itip, retrieval, times
from backend.ical.contentlines import Component, Prop
from backend.ical.freebusy import PRODID
from backend.services import access, compute, items, locks, principals, scheduling
from backend.services.access import Caller
from backend.services.freebusy import in_range
from backend.settings import DavSettings

UTC_NAME = 'UTC'
_RRULE = re.compile(r'^FREQ=[A-Z]+(;[A-Z]+=[A-Za-z0-9,+:-]+)*$')
_ALARM = re.compile(r'^-PT?([0-9]{1,8})([MHDW])$')
_ALARM_MINUTES = {'M': 1, 'H': 60, 'D': 1440, 'W': 10080}
CUTYPES = {DavPrincipalKind.ROOM: 'ROOM', DavPrincipalKind.RESOURCE: 'RESOURCE', DavPrincipalKind.GROUP: 'GROUP'}


class Visibility(enum.StrEnum):
  """CLASS of an event: whether other people see its details.

  Attributes:
    PUBLIC: Everybody with access to the calendar sees it.
    PRIVATE: Others only see that the time is taken.
    CONFIDENTIAL: Like private.
  """

  PUBLIC = 'public'
  PRIVATE = 'private'
  CONFIDENTIAL = 'confidential'


class EventStatus(enum.StrEnum):
  """STATUS of an event.

  Attributes:
    CONFIRMED: Takes place.
    TENTATIVE: Not certain yet.
    CANCELLED: Does not take place.
  """

  CONFIRMED = 'confirmed'
  TENTATIVE = 'tentative'
  CANCELLED = 'cancelled'


class Answer(enum.StrEnum):
  """Participation status of an attendee.

  Attributes:
    NEEDS_ACTION: No answer yet.
    ACCEPTED: Takes part.
    TENTATIVE: Perhaps.
    DECLINED: Does not take part.
    DELEGATED: Sent somebody else.
  """

  NEEDS_ACTION = 'needs-action'
  ACCEPTED = 'accepted'
  TENTATIVE = 'tentative'
  DECLINED = 'declined'
  DELEGATED = 'delegated'


@dataclasses.dataclass(frozen=True, slots=True)
class Attendee:
  """Somebody who is invited.

  Attributes:
    email: E-mail address.
    name: Display name.
    status: The answer.
    optional: Need not take part.
  """

  email: str
  name: str = ''
  status: Answer = Answer.NEEDS_ACTION
  optional: bool = False


@dataclasses.dataclass(frozen=True, slots=True)
class EventData:
  """The editable fields of an event.

  Attributes:
    summary: Title.
    start: Start as wall-clock time in `timezone`, or a date for all-day events.
    end: End, exclusive; same form as `start`.
    timezone: IANA name; None = floating (the same wall-clock time everywhere).
    description: Notes.
    location: Where.
    url: Link.
    rrule: Recurrence rule (RFC 5545 RECUR), '' = once.
    status: Status.
    transparent: Does not block the time.
    visibility: Who sees the details.
    categories: Tags.
    alarms: Reminders, in minutes before the start.
    attendees: Who is invited (without the organizer).
  """

  summary: str
  start: times.Moment
  end: times.Moment
  timezone: str | None = None
  description: str = ''
  location: str = ''
  url: str = ''
  rrule: str = ''
  status: EventStatus = EventStatus.CONFIRMED
  transparent: bool = False
  visibility: Visibility = Visibility.PUBLIC
  categories: tuple[str, ...] = ()
  alarms: tuple[int, ...] = ()
  attendees: tuple[Attendee, ...] = ()


@dataclasses.dataclass(frozen=True, slots=True)
class Occurrence:
  """An event instance in the calendar view.

  Attributes:
    item_id: The object.
    collection: Its calendar.
    instance: The instance.
    key: RECURRENCE-ID value of the instance, '' for single events.
    reduced: Details are hidden from the caller.
    answer: The calendar owner's answer, if invited.
    role: The calendar owner's role in the meeting.
  """

  item_id: uuid.UUID
  collection: Collection
  instance: ical.Instance
  key: str
  reduced: bool
  answer: Answer | None
  role: itip.Role


@dataclasses.dataclass(frozen=True, slots=True)
class EventView:
  """One event with everything the editor shows.

  Attributes:
    item: The object.
    data: The fields (of the instance, if one was asked for).
    recurring: It is a series.
    key: RECURRENCE-ID value of the instance, '' for the whole object.
    reduced: Details are hidden from the caller.
    organizer: Who invites, if it is a meeting.
    role: The calendar owner's role in the meeting.
    answer: The calendar owner's answer, if invited.
  """

  item: Item
  data: EventData
  recurring: bool
  key: str
  reduced: bool
  organizer: Attendee | None
  role: itip.Role
  answer: Answer | None


# --- reading ------------------------------------------------------------------------------------------------------------


def _wall(value: times.Moment) -> times.Moment:
  return value.replace(tzinfo=None) if isinstance(value, dt.datetime) else value


def _time_of(prop: Prop | None, value: times.Moment) -> tuple[times.Moment, str | None]:
  # the wall-clock time and the timezone as the editor shows them
  if times.is_date(value) or not isinstance(value, dt.datetime) or value.tzinfo is None:
    return value, None
  tzid = prop.param('TZID') if prop is not None else None
  if tzid is not None and times.timezone_by_id(tzid) is not None:
    return _wall(value), tzid
  if tzid is not None and (named := times.timezone_by_id(str(value.tzinfo))) is not None:
    return _wall(value.astimezone(named)), str(value.tzinfo)
  return _wall(value.astimezone(dt.UTC)), UTC_NAME


def _answer_of(prop: Prop | None) -> Answer | None:
  if prop is None:
    return None
  status = (prop.param('PARTSTAT') or 'NEEDS-ACTION').lower()
  return Answer(status) if status in set(Answer) else Answer.NEEDS_ACTION


def _person(prop: Prop) -> Attendee:
  return Attendee(
    itip.normalize_address(prop.value).removeprefix('mailto:'),
    prop.param('CN') or '',
    _answer_of(prop) or Answer.NEEDS_ACTION,
    (prop.param('ROLE') or '').upper() == 'OPT-PARTICIPANT',
  )


def _alarms(component: Component) -> tuple[int, ...]:
  found = set()
  for alarm in component.children:
    trigger = alarm.get('TRIGGER') if alarm.name == 'VALARM' else None
    if trigger is None:
      continue
    match = _ALARM.match(trigger.value.strip().upper())
    if match is not None and (trigger.param('RELATED') or 'START').upper() == 'START':
      found.add(int(match.group(1)) * _ALARM_MINUTES[match.group(2)])
    elif trigger.value.strip().lstrip('-').upper() in {'PT0S', 'PT0M', 'P0D'}:
      found.add(0)
  return tuple(sorted(found))


def _split_list(value: str) -> list[str]:
  return [contentlines.unescape(item).strip() for item in re.split(r'(?<!\\),', value) if item.strip()]


def categories_of(component: Component) -> list[str]:
  """The tags of an event.

  Args:
    component: The VEVENT.

  Returns:
    The tags.
  """
  return [name for prop in component.all('CATEGORIES') for name in _split_list(prop.value)]


def read(tree: Component, component: Component) -> EventData:
  """The fields of a component.

  Args:
    tree: The object it belongs to.
    component: The VEVENT.

  Returns:
    The fields.

  Raises:
    DavError: 422 without a start.
  """
  single = Component('VCALENDAR', tree.props, [*(item for item in tree.children if item.name == 'VTIMEZONE'), component])
  limits = next((ical.span(item) for item in ical.to_icalendar(single).walk(component.name)), None)
  if limits is None:
    raise DavError(422, 'the event has no start')
  start, timezone = _time_of(component.get('DTSTART'), limits[0])
  end, _ = _time_of(component.get('DTEND') or component.get('DTSTART'), limits[1])
  organizer = component.value('ORGANIZER')
  status = component.value('STATUS').strip().lower()
  visibility = component.value('CLASS').strip().lower()
  rrule = component.get('RRULE')
  return EventData(
    summary=component.value('SUMMARY'),
    start=start,
    end=end,
    timezone=timezone,
    description=component.value('DESCRIPTION'),
    location=component.value('LOCATION'),
    url=component.value('URL'),
    rrule=rrule.value.strip() if rrule is not None else '',
    status=EventStatus(status) if status in set(EventStatus) else EventStatus.CONFIRMED,
    transparent=component.value('TRANSP').strip().upper() == 'TRANSPARENT',
    visibility=Visibility(visibility) if visibility in set(Visibility) else Visibility.PUBLIC,
    categories=tuple(categories_of(component)),
    alarms=_alarms(component),
    attendees=tuple(
      _person(prop) for prop in component.all('ATTENDEE') if not organizer or itip.normalize_address(prop.value) != itip.normalize_address(organizer)
    ),
  )


def key_of(tree: Component, moment: times.Moment | None) -> str:
  """The RECURRENCE-ID value of an instance, in the form of the series' start.

  Args:
    tree: The object.
    moment: Original start of the instance.

  Returns:
    The value, '' for None.
  """
  if moment is None:
    return ''
  if not isinstance(moment, dt.datetime):
    return moment.strftime('%Y%m%d')
  start = ical.master_of(tree).get('DTSTART')
  if moment.tzinfo is not None and start is not None and start.value.strip().endswith('Z'):
    return times.format_utc(moment)
  return moment.strftime('%Y%m%dT%H%M%S')


def _owner_address(collection: Collection) -> str:
  return f'mailto:{collection.owner.email}' if collection.owner.email is not None else ''


def _calculated(
  texts: list[str], start: dt.datetime, end: dt.datetime, *, details: bool, timezone: dt.tzinfo, limit: int
) -> list[tuple[Component, bool, list[ical.Instance]]]:
  # of every object what the caller may see, whether something is hidden, and its instances in the window
  result = []
  for text in texts:
    tree = ical.parse_tree(text)
    reduced = not details and retrieval.is_private(tree)
    if reduced:
      tree = retrieval.hide_details(tree)
    # one very dense series (perhaps from an invitation) must not make the whole view fail
    result.append((tree, reduced, ical.instances(tree, start, end, timezone=timezone, limit=limit, cut=True)))
  return result


async def occurrences(
  session: AsyncSession, caller: Caller, calendars: list[tuple[Collection, Privilege]], start: dt.datetime, end: dt.datetime, *, limit: int
) -> list[Occurrence]:
  """Event instances of some calendars in a window.

  Args:
    session: The database session.
    caller: Who asks.
    calendars: The calendars with the caller's privileges on them.
    start: Start of the window (UTC).
    end: End of the window (UTC).
    limit: Most instances per event.

  Returns:
    The instances, ordered by start.

  Raises:
    DavError: 422 if an event has too many instances.
  """
  result: list[Occurrence] = []
  for collection, mask in calendars:
    if collection.kind != CollectionKind.CALENDAR or not mask & Privilege.READ_CONTENT:
      continue
    details = access.sees_details(caller, collection, mask)
    timezone = times.timezone_of(collection.timezone)
    address = _owner_address(collection)
    async for part in items.in_parts(session, Item.collection_id == collection.id, Item.component == 'VEVENT', in_range(start, end)):
      calculated = await compute.run(_calculated, [item.data for item in part], start, end, details=details, timezone=timezone, limit=limit)
      for item, (tree, reduced, found) in zip(part, calculated, strict=True):
        role = itip.role_of(tree, address)
        for instance in found:
          answer = _answer_of(itip.attendee(instance.source, address)) if role == itip.Role.ATTENDEE else None
          result.append(Occurrence(item.id, collection, instance, key_of(tree, instance.recurrence_id), reduced, answer, role))
  return sorted(result, key=lambda row: (row.instance.start, row.instance.end, row.instance.source.value('SUMMARY')))


async def view(caller: Caller, item: Item, collection: Collection, mask: Privilege, key: str = '') -> EventView:
  """An event for the editor.

  Args:
    caller: Who asks.
    item: The object.
    collection: Its calendar.
    mask: The caller's privileges.
    key: RECURRENCE-ID value of one instance; '' = the whole object.

  Returns:
    The event.
  """
  tree = ical.parse_tree(item.data)
  reduced = not access.sees_details(caller, collection, mask) and retrieval.is_private(tree)
  if reduced:
    tree = retrieval.hide_details(tree)
  component = await compute.run(_component, tree, key)
  organizer = component.get('ORGANIZER')
  address = _owner_address(collection)
  role = itip.role_of(tree, address)
  answer = _answer_of(itip.attendee(component, address)) if role == itip.Role.ATTENDEE else None
  person = _person(organizer) if organizer is not None else None
  return EventView(item, read(tree, component), ical.is_recurring(tree), key, reduced, person, role, answer)


def _component(tree: Component, key: str) -> Component:
  # the override of an instance, created if there is none yet
  if not key:
    return ical.master_of(tree)
  existing = itip.by_recurrence(tree).get(key)
  if existing is not None:
    return existing
  master = ical.master_of(tree)
  moments = [_parse_key(key)]
  day = dt.timedelta(days=2)
  found = ical.instances(tree, moments[0] - day, moments[0] + day) if ical.is_recurring(tree) else []
  if key not in {key_of(tree, instance.recurrence_id) for instance in found}:
    raise DavError(404, 'the event does not take place at this time')
  created = itip.new_override(tree, master, key)
  if created is None:
    raise DavError(404, 'the event does not take place at this time')
  return created


def _parse_key(key: str) -> dt.datetime:
  for pattern in ('%Y%m%d', '%Y%m%dT%H%M%S', times.UTC_FORMAT):
    try:
      return dt.datetime.strptime(key, pattern).replace(tzinfo=dt.UTC)
    except ValueError:
      continue
  raise DavError(422, 'invalid recurrence id')


# --- writing ------------------------------------------------------------------------------------------------------------


def _time_prop(name: str, value: times.Moment, timezone: str | None) -> Prop:
  if not isinstance(value, dt.datetime):
    return Prop(name, value.strftime('%Y%m%d'), {'VALUE': ['DATE']})
  text = value.strftime('%Y%m%dT%H%M%S')
  if timezone == UTC_NAME:
    return Prop(name, f'{text}Z')
  return Prop(name, text, {'TZID': [timezone]} if timezone is not None else {})


def _check(data: EventData) -> None:
  if isinstance(data.start, dt.datetime) != isinstance(data.end, dt.datetime):
    raise DavError(422, 'start and end must both be dates or both be times')
  if any(isinstance(value, dt.datetime) and value.tzinfo is not None for value in (data.start, data.end)):
    raise DavError(422, 'start and end are wall-clock times; the timezone is given separately')
  if data.end < data.start or (data.end == data.start and not isinstance(data.start, dt.datetime)):
    raise DavError(422, 'the end is before the start')
  if data.timezone not in {None, UTC_NAME} and times.timezone_by_id(data.timezone or '') is None:
    raise DavError(422, f'unknown timezone {data.timezone}')
  if data.rrule and not _RRULE.match(data.rrule):
    raise DavError(422, 'invalid recurrence rule')


def _set_text(component: Component, name: str, text: str) -> None:
  if text:
    prop = component.get(name)
    component.set(name, text if name == 'URL' else contentlines.escape(text), dict(prop.params) if prop is not None else {})
  else:
    component.remove(name)


def _set_alarms(component: Component, minutes: tuple[int, ...]) -> None:
  # only the simple reminders the editor shows are replaced; others (e-mail, absolute, after the start) stay
  component.children = [item for item in component.children if item.name != 'VALARM' or not _alarms(Component('VEVENT', [], [item]))]
  for value in sorted(set(minutes)):
    trigger = Prop('TRIGGER', f'-PT{value}M' if value else 'PT0S')
    description = Prop('DESCRIPTION', contentlines.escape(component.value('SUMMARY')) or 'Reminder')
    component.children.append(Component('VALARM', [Prop('ACTION', 'DISPLAY'), trigger, description]))


async def _set_attendees(session: AsyncSession, component: Component, attendees: tuple[Attendee, ...], owner: DavPrincipal) -> None:
  if not attendees:
    component.remove('ATTENDEE', 'ORGANIZER')
    return
  if owner.email is None:
    raise DavError(422, 'invitations need a calendar of a person, room or resource')
  address = f'mailto:{owner.email}'
  existing = {itip.normalize_address(prop.value): prop for prop in component.all('ATTENDEE')}
  component.remove('ATTENDEE')
  if component.get('ORGANIZER') is None:
    component.props.append(Prop('ORGANIZER', address, {'CN': [owner.display_name]}))
  own = {'CN': [owner.display_name], 'ROLE': ['CHAIR'], 'PARTSTAT': ['ACCEPTED']}
  component.props.append(existing.get(address) or Prop('ATTENDEE', address, own))
  for person in attendees:
    target = f'mailto:{person.email.strip().lower()}'
    if target == address:
      continue
    prop = existing.get(target)
    if prop is None:
      principal = await principals.by_address(session, target)
      name = person.name or (principal.display_name if principal is not None else '')
      params = {'CN': [name]} if name else {}
      if principal is not None and principal.kind in CUTYPES:
        params['CUTYPE'] = [CUTYPES[principal.kind]]
      prop = Prop('ATTENDEE', target, {**params, 'PARTSTAT': ['NEEDS-ACTION'], 'RSVP': ['TRUE']})
    prop.params['ROLE'] = ['OPT-PARTICIPANT' if person.optional else 'REQ-PARTICIPANT']
    component.props.append(prop)


def _shift_exceptions(tree: Component, before: EventData, after: EventData) -> None:
  # moving a series moves its exceptions along; if the kind of time changes they cannot be matched any more
  same_form = before.timezone == after.timezone and isinstance(before.start, dt.datetime) == isinstance(after.start, dt.datetime)
  master = ical.master_of(tree)
  if not same_form:
    master.remove('EXDATE', 'RDATE')
    tree.children = [item for item in tree.children if item.get('RECURRENCE-ID') is None]
    return
  delta = after.start - before.start

  def moved(value: str) -> str:
    text = value.strip()
    pattern = '%Y%m%d' if len(text) == 8 else times.UTC_FORMAT if text.endswith('Z') else '%Y%m%dT%H%M%S'
    return (dt.datetime.strptime(text, pattern).replace(tzinfo=dt.UTC) + delta).strftime(pattern)

  try:
    for component in ical.main_components(tree):
      for prop in component.props:
        if prop.name in {'EXDATE', 'RECURRENCE-ID'}:
          prop.value = ','.join(moved(value) for value in prop.value.split(','))
  except ValueError as exc:
    raise DavError(422, 'the exceptions of this series cannot be moved; edit it in another calendar application') from exc


async def _write(session: AsyncSession, tree: Component, component: Component, data: EventData, owner: DavPrincipal, *, is_new: bool) -> None:
  _check(data)
  before = None if is_new else read(tree, component)
  timed = before is None or (before.start, before.end, before.timezone) != (data.start, data.end, data.timezone)
  if timed:
    if before is not None and component.get('RECURRENCE-ID') is None and ical.is_recurring(tree) and before.start != data.start:
      _shift_exceptions(tree, before, data)
    for name, value in (('DTSTART', data.start), ('DTEND', data.end)):
      prop = _time_prop(name, value, data.timezone)
      component.set(name, prop.value, prop.params)
    component.remove('DURATION')
  if component.get('RECURRENCE-ID') is None:
    if data.rrule:
      component.set('RRULE', data.rrule)
    else:
      component.remove('RRULE', 'RDATE', 'EXDATE')
      tree.children = [item for item in tree.children if item.get('RECURRENCE-ID') is None]
  for name, text in (('SUMMARY', data.summary), ('DESCRIPTION', data.description), ('LOCATION', data.location), ('URL', data.url)):
    _set_text(component, name, text)
  component.set('STATUS', data.status.value.upper())
  component.set('TRANSP', 'TRANSPARENT' if data.transparent else 'OPAQUE')
  component.set('CLASS', data.visibility.value.upper())
  component.remove('CATEGORIES')
  if data.categories:
    component.set('CATEGORIES', ','.join(contentlines.escape(name) for name in data.categories))
  _set_alarms(component, data.alarms)
  await _set_attendees(session, component, data.attendees, owner)
  significant = before is None or timed or before.rrule != data.rrule or before.location != data.location or before.status != data.status
  _touch(component, significant=significant)
  _add_timezones(tree)


def _touch(component: Component, *, significant: bool) -> None:
  now = times.format_utc(utcnow())
  component.set('DTSTAMP', now)
  component.set('LAST-MODIFIED', now)
  sequence = component.value('SEQUENCE').strip()
  if significant:
    component.set('SEQUENCE', str(int(sequence) + 1 if re.fullmatch(r'[0-9]{1,9}', sequence) else 0))


def _add_timezones(tree: Component) -> None:
  present = {item.value('TZID') for item in tree.children if item.name == 'VTIMEZONE'}
  used = {tzid for item in ical.main_components(tree) for prop in item.props for tzid in prop.params.get('TZID', ())}
  for tzid in sorted(used - present):
    tree.children.insert(0, contentlines.parse(times.vtimezone(tzid))[0].children[0])


@dataclasses.dataclass(frozen=True, slots=True)
class Editor:
  """Changes the events of one calendar on behalf of a caller.

  Attributes:
    session: The database session.
    caller: Who acts.
    collection: The calendar.
    mask: The caller's privileges on it.
    settings: DAV settings.
  """

  session: AsyncSession
  caller: Caller
  collection: Collection
  mask: Privilege
  settings: DavSettings

  def _need(self, privilege: Privilege) -> None:
    if not self.mask & privilege:
      raise DavError(403, 'you cannot change entries of this calendar')

  async def _open(self, item: Item, etag: str | None, *, removing: bool = False) -> tuple[int, Item, Component]:
    seq = await items.lock_collection(self.session, self.collection)
    await locks.check(self.session, self.collection, item.name, membership=removing)
    current = await items.find(self.session, self.collection, item.name)
    if current is None:
      raise DavError(404, 'the event was deleted meanwhile')
    if etag is not None and current.etag != etag:
      raise DavError(412, 'the event was changed meanwhile; reload it')
    tree = ical.parse_tree(current.data)
    if not access.sees_details(self.caller, self.collection, self.mask) and retrieval.is_private(tree):
      raise DavError(403, 'this event is private')
    return seq, current, tree

  async def _save(self, name: str, tree: Component, seq: int, existing: Item | None) -> Item:
    saved = await scheduling.save(
      self.session, self.collection, name, contentlines.serialize(tree), seq=seq, settings=self.settings, existing=existing, mask=self.mask
    )
    return saved.item

  async def create(self, data: EventData) -> Item:
    """Add an event.

    Args:
      data: Its fields.

    Returns:
      The stored object.
    """
    self._need(Privilege.BIND)
    uid = str(uuid.uuid4())
    event = Component('VEVENT', [Prop('UID', uid), Prop('CREATED', times.format_utc(utcnow()))])
    tree = Component('VCALENDAR', [Prop('VERSION', '2.0'), Prop('PRODID', PRODID), Prop('CALSCALE', 'GREGORIAN')], [event])
    await _write(self.session, tree, event, data, self.collection.owner, is_new=True)
    seq = await items.lock_collection(self.session, self.collection)
    await locks.check(self.session, self.collection, f'{uid}.ics', membership=True)
    return await self._save(f'{uid}.ics', tree, seq, None)

  async def update(self, item: Item, data: EventData, *, key: str = '', etag: str | None = None) -> Item:
    """Change an event, or one instance of a series.

    Args:
      item: The object.
      data: The new fields.
      key: RECURRENCE-ID value of the instance; '' = the whole object.
      etag: The version the change is based on.

    Returns:
      The stored object.
    """
    self._need(Privilege.WRITE_CONTENT)
    seq, current, tree = await self._open(item, etag)
    await _write(self.session, tree, _component(tree, key), data, self.collection.owner, is_new=False)
    return await self._save(current.name, tree, seq, current)

  async def delete(self, item: Item, *, key: str = '', etag: str | None = None) -> None:
    """Delete an event, or one instance of a series.

    Args:
      item: The object.
      key: RECURRENCE-ID value of the instance; '' = the whole object.
      etag: The version the deletion is based on.
    """
    self._need(Privilege.UNBIND if not key else Privilege.WRITE_CONTENT)
    seq, current, tree = await self._open(item, etag, removing=not key)
    if not key:
      await scheduling.removed(self.session, self.collection, current, settings=self.settings, mask=self.mask)
      await items.delete(self.session, self.collection, current, seq=seq)
      return
    master = ical.master_of(tree)
    start = master.get('DTSTART')
    if start is None or not ical.is_recurring(tree):
      raise DavError(404, 'the event is not a series')
    tree.children = [child for child in tree.children if child.name != master.name or itip.recurrence_key(child) != key]
    master.props.append(Prop('EXDATE', key, dict(start.params)))
    _touch(master, significant=True)
    await self._save(current.name, tree, seq, current)

  async def answer(self, item: Item, status: Answer, *, key: str = '') -> Item:
    """Answer an invitation; the organizer is told.

    Args:
      item: The object.
      status: The answer.
      key: RECURRENCE-ID value of one instance; '' = all.

    Returns:
      The stored object.
    """
    self._need(Privilege.WRITE_CONTENT)
    seq, current, tree = await self._open(item, None)
    address = _owner_address(self.collection)
    if itip.role_of(tree, address) != itip.Role.ATTENDEE:
      raise DavError(409, 'the owner of this calendar is not invited to this event')
    targets = [await compute.run(_component, tree, key)] if key else ical.main_components(tree)
    for component in targets:
      own = itip.attendee(component, address)
      if own is not None:
        own.params['PARTSTAT'] = [status.value.upper()]
        own.params.pop('RSVP', None)
    return await self._save(current.name, tree, seq, current)
