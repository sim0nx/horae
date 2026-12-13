"""Events for the calendar view: instances in a time window, editing, answers to invitations, free/busy."""

import datetime as dt
import uuid
from typing import Annotated

import fastapi
import pydantic

from backend.api import state as app_state
from backend.api.v1.access import CurrentCaller, collection_of, item_of
from backend.api.v1.schemas import Email, Strict
from backend.dav.errors import DavError
from backend.dav.privileges import Privilege
from backend.db.engine import DbSession
from backend.db.models import Collection, CollectionKind, Item
from backend.ical import calendar as ical
from backend.ical import times
from backend.ical.freebusy import BusyType
from backend.ical.itip import Role
from backend.services import access
from backend.services import events as event_service
from backend.services import freebusy as freebusy_service
from backend.services import principals as principal_service
from backend.services.access import Caller
from backend.services.events import Answer, Attendee, Editor, EventData, EventStatus, Visibility

router = fastapi.APIRouter(prefix='/events', tags=['events'])

MAX_WINDOW = dt.timedelta(days=400)
Text = Annotated[str, pydantic.StringConstraints(max_length=20_000)]
Short = Annotated[str, pydantic.StringConstraints(strip_whitespace=True, max_length=1000)]
Key = Annotated[str, fastapi.Query(max_length=32, description='RECURRENCE-ID value of one instance of a series')]


class OccurrenceOut(pydantic.BaseModel):
  """An event in the calendar view.

  Attributes:
    item_id: The stored object (all instances of a series share it).
    collection_id: Its calendar.
    key: Identifies the instance of a series, '' for single events.
    summary: Title.
    location: Where.
    all_day: Without a time of day; `start` and `end` are dates then.
    start: Start: a UTC time, or a date.
    end: End (exclusive).
    recurring: It belongs to a series.
    status: Status.
    transparent: Does not block the time.
    visibility: Who sees the details.
    reduced: Details are hidden from the caller.
    role: Role of the calendar's owner in the meeting.
    answer: The owner's answer, if invited.
    categories: Tags.
  """

  item_id: uuid.UUID
  collection_id: uuid.UUID
  key: str
  summary: str
  location: str
  all_day: bool
  start: str
  end: str
  recurring: bool
  status: EventStatus
  transparent: bool
  visibility: Visibility
  reduced: bool
  role: Role
  answer: Answer | None
  categories: list[str]


class AttendeeIn(Strict):
  """Somebody to invite.

  Attributes:
    email: E-mail address.
    name: Display name.
    optional: Need not take part.
  """

  email: Email
  name: Annotated[str, pydantic.StringConstraints(strip_whitespace=True, max_length=200)] = ''
  optional: bool = False


class AttendeeOut(pydantic.BaseModel):
  """Somebody who is invited.

  Attributes:
    email: E-mail address.
    name: Display name.
    optional: Need not take part.
    status: The answer.
  """

  email: str
  name: str
  optional: bool
  status: Answer

  @classmethod
  def of(cls, row: Attendee) -> 'AttendeeOut':
    """Build from the service's type.

    Args:
      row: The attendee.

    Returns:
      The API representation.
    """
    return cls(email=row.email, name=row.name, optional=row.optional, status=row.status)


class EventIn(Strict):
  """The fields of an event.

  Attributes:
    summary: Title.
    all_day: Without a time of day.
    start: Wall-clock time in `timezone` (`2026-03-01T10:00`), or a date for all-day events.
    end: End, exclusive; same form.
    timezone: IANA name; None = the same wall-clock time everywhere (floating).
    description: Notes.
    location: Where.
    url: Link.
    rrule: Recurrence rule (RFC 5545), '' = once. Ignored when one instance is changed.
    status: Status.
    transparent: Does not block the time.
    visibility: Who sees the details.
    categories: Tags.
    alarms: Reminders, in minutes before the start.
    attendees: Who is invited.
  """

  summary: Short
  all_day: bool = False
  start: str
  end: str
  timezone: str | None = None
  description: Text = ''
  location: Short = ''
  url: Annotated[str, pydantic.StringConstraints(strip_whitespace=True, max_length=2000, pattern=r'^\S*$')] = ''
  rrule: Annotated[str, pydantic.StringConstraints(strip_whitespace=True, max_length=500)] = ''
  status: EventStatus = EventStatus.CONFIRMED
  transparent: bool = False
  visibility: Visibility = Visibility.PUBLIC
  categories: list[Short] = pydantic.Field(default_factory=list, max_length=200)
  alarms: list[Annotated[int, pydantic.Field(ge=0, le=525_600)]] = pydantic.Field(default_factory=list, max_length=50)
  attendees: list[AttendeeIn] = pydantic.Field(default_factory=list, max_length=10000)

  def _moment(self, text: str) -> times.Moment:
    try:
      value = dt.date.fromisoformat(text) if self.all_day else dt.datetime.fromisoformat(text)
    except ValueError as exc:
      raise DavError(422, f'{text!r} is not a valid {"date" if self.all_day else "time"}') from exc
    return value

  def data(self) -> EventData:
    """Convert for the service.

    Returns:
      The fields.
    """
    return EventData(
      summary=self.summary,
      start=self._moment(self.start),
      end=self._moment(self.end),
      timezone=None if self.all_day else self.timezone,
      description=self.description,
      location=self.location,
      url=self.url,
      rrule=self.rrule.upper().removeprefix('RRULE:'),
      status=self.status,
      transparent=self.transparent,
      visibility=self.visibility,
      categories=tuple(dict.fromkeys(name for name in self.categories if name)),
      alarms=tuple(self.alarms),
      attendees=tuple(Attendee(item.email, item.name, optional=item.optional) for item in self.attendees),
    )


class EventCreate(EventIn):
  """A new event.

  Attributes:
    collection_id: The calendar.
  """

  collection_id: uuid.UUID


class EventUpdate(EventIn):
  """New fields of an event.

  Attributes:
    etag: The version the change is based on; a newer one is not overwritten (412).
  """

  etag: str | None = None


class EventOut(pydantic.BaseModel):
  """An event with everything the editor shows.

  Attributes:
    item_id: The stored object.
    collection_id: Its calendar.
    etag: Version.
    key: The instance, '' for the whole object.
    recurring: It is a series.
    reduced: Details are hidden from the caller.
    can_edit: The caller may change it (attendees can only answer).
    can_answer: The calendar's owner is invited and the caller may answer.
    role: Role of the calendar's owner in the meeting.
    answer: The owner's answer, if invited.
    organizer: Who invites.
    summary: Title.
    all_day: Without a time of day.
    start: Wall-clock time in `timezone`, or a date.
    end: End, exclusive; same form.
    timezone: IANA name; None = floating.
    description: Notes.
    location: Where.
    url: Link.
    rrule: Recurrence rule, '' = once.
    status: Status.
    transparent: Does not block the time.
    visibility: Who sees the details.
    categories: Tags.
    alarms: Reminders, in minutes before the start.
    attendees: Who is invited.
  """

  item_id: uuid.UUID
  collection_id: uuid.UUID
  etag: str
  key: str
  recurring: bool
  reduced: bool
  can_edit: bool
  can_answer: bool
  role: Role
  answer: Answer | None
  organizer: AttendeeOut | None
  summary: str
  all_day: bool
  start: str
  end: str
  timezone: str | None
  description: str
  location: str
  url: str
  rrule: str
  status: EventStatus
  transparent: bool
  visibility: Visibility
  categories: list[str]
  alarms: list[int]
  attendees: list[AttendeeOut]


class AnswerIn(Strict):
  """Answer to an invitation.

  Attributes:
    status: The answer.
    key: One instance of a series; '' = all.
  """

  status: Answer
  key: Annotated[str, pydantic.StringConstraints(max_length=32)] = ''


class BusyOut(pydantic.BaseModel):
  """Busy time.

  Attributes:
    start: Start (UTC).
    end: End (UTC).
    type: Kind of busy time.
  """

  start: dt.datetime
  end: dt.datetime
  type: BusyType


class FreeBusyOut(pydantic.BaseModel):
  """Busy times of one person, room or resource.

  Attributes:
    email: The address asked for.
    known: A local principal whose free/busy time the caller may see.
    busy: The busy times.
  """

  email: str
  known: bool
  busy: list[BusyOut]


async def _present(caller: Caller, item: Item, collection: Collection, mask: Privilege, key: str = '') -> EventOut:
  view = await event_service.view(caller, item, collection, mask, key)
  data = view.data
  can_write = bool(mask & Privilege.WRITE_CONTENT) and not view.reduced
  return EventOut(
    item_id=item.id,
    collection_id=collection.id,
    etag=item.etag,
    key=key,
    recurring=view.recurring,
    reduced=view.reduced,
    can_edit=can_write and view.role != Role.ATTENDEE,
    can_answer=can_write and view.role == Role.ATTENDEE,
    role=view.role,
    answer=view.answer,
    organizer=AttendeeOut.of(view.organizer) if view.organizer is not None else None,
    summary=data.summary,
    all_day=times.is_date(data.start),
    start=data.start.isoformat(),
    end=data.end.isoformat(),
    timezone=data.timezone,
    description=data.description,
    location=data.location,
    url=data.url,
    rrule=data.rrule,
    status=data.status,
    transparent=data.transparent,
    visibility=data.visibility,
    categories=list(data.categories),
    alarms=list(data.alarms),
    attendees=[AttendeeOut.of(row) for row in data.attendees],
  )


def _window(start: dt.datetime, end: dt.datetime) -> tuple[dt.datetime, dt.datetime]:
  if start.tzinfo is None or end.tzinfo is None:
    raise DavError(422, 'the window needs times with an offset')
  if not start < end <= start + MAX_WINDOW:
    raise DavError(422, f'the window must be positive and at most {MAX_WINDOW.days} days long')
  return start.astimezone(dt.UTC), end.astimezone(dt.UTC)


@router.get('')
async def list_events(
  *,
  request: fastapi.Request,
  session: DbSession,
  caller: CurrentCaller,
  start: dt.datetime,
  end: dt.datetime,
  collection: Annotated[list[uuid.UUID] | None, fastapi.Query()] = None,
) -> list[OccurrenceOut]:
  """Event instances in a time window.

  Args:
    request: The current request.
    session: The database session.
    caller: The caller.
    start: Start of the window.
    end: End of the window.
    collection: Only these calendars; default: all the caller can see.

  Returns:
    The instances, ordered by start.
  """
  start, end = _window(start, end)
  calendars = [pair for pair in await access.accessible(session, caller) if collection is None or pair[0].id in collection]
  limit = app_state.settings(request).dav.max_instances
  result = []
  for row in await event_service.occurrences(session, caller, calendars, start, end, limit=limit):
    all_day = times.is_date(row.instance.raw_start)
    source = row.instance.source
    status, visibility = source.value('STATUS').strip().lower(), source.value('CLASS').strip().lower()
    result.append(
      OccurrenceOut(
        item_id=row.item_id,
        collection_id=row.collection.id,
        key=row.key,
        summary=source.value('SUMMARY'),
        location=source.value('LOCATION'),
        all_day=all_day,
        start=row.instance.raw_start.isoformat() if all_day else row.instance.start.isoformat(),
        end=row.instance.raw_end.isoformat() if all_day else row.instance.end.isoformat(),
        recurring=bool(row.key),
        status=EventStatus(status) if status in set(EventStatus) else EventStatus.CONFIRMED,
        transparent=source.value('TRANSP').strip().upper() == 'TRANSPARENT',
        visibility=Visibility(visibility) if visibility in set(Visibility) else Visibility.PUBLIC,
        reduced=row.reduced,
        role=row.role,
        answer=row.answer,
        categories=event_service.categories_of(source),
      )
    )
  return result


@router.get('/freebusy')
async def free_busy(
  *,
  request: fastapi.Request,
  session: DbSession,
  caller: CurrentCaller,
  start: dt.datetime,
  end: dt.datetime,
  email: Annotated[list[Email], fastapi.Query(min_length=1, max_length=100)],
) -> list[FreeBusyOut]:
  """When people, rooms and resources are busy, to find a time for a meeting.

  Args:
    request: The current request.
    session: The database session.
    caller: The caller.
    start: Start of the window.
    end: End of the window.
    email: Their addresses.

  Returns:
    Busy times per address.

  Raises:
    DavError: 422 if an event has too many instances.
  """
  start, end = _window(start, end)
  result = []
  for address in email:
    principal = await principal_service.by_address(session, f'mailto:{address}')
    allowed = Privilege.QUERY_FREEBUSY | Privilege.READ_FREE_BUSY
    if principal is None or not await access.privileges_on_owner(session, caller, principal) & allowed:
      result.append(FreeBusyOut(email=address, known=False, busy=[]))
      continue
    try:
      periods = await freebusy_service.busy_of(session, principal, start, end, limit=app_state.settings(request).dav.max_instances)
    except ical.TooManyInstancesError as exc:
      raise DavError(422, str(exc)) from exc
    result.append(FreeBusyOut(email=address, known=True, busy=[BusyOut(start=row.start, end=row.end, type=row.busy) for row in periods]))
  return result


def _audited(request: fastapi.Request, item: Item, collection: Collection) -> Item:
  # the title of an event is private: the audit log names the calendar and the object
  request.state.audit_target = ('event', str(item.id), f'{collection.owner.name}/{collection.display_name}')
  return item


@router.post('', status_code=201)
async def create_event(body: EventCreate, request: fastapi.Request, session: DbSession, caller: CurrentCaller) -> EventOut:
  """Create an event; attendees are invited.

  Args:
    body: The event.
    request: The current request.
    session: The database session.
    caller: The caller.

  Returns:
    The event.

  Raises:
    DavError: 422 if the collection is not a calendar.
  """
  collection, mask = await collection_of(session, caller, body.collection_id, Privilege.BIND)
  if collection.kind != CollectionKind.CALENDAR:
    raise DavError(422, 'events are stored in calendars')
  editor = Editor(session, caller, collection, mask, app_state.settings(request).dav)
  item = await editor.create(body.data())
  return await _present(caller, _audited(request, item, collection), collection, mask)


@router.get('/{item_id}')
async def get_event(item_id: uuid.UUID, session: DbSession, caller: CurrentCaller, key: Key = '') -> EventOut:
  """An event, or one instance of a series.

  Args:
    item_id: The stored object.
    session: The database session.
    caller: The caller.
    key: The instance.

  Returns:
    The event.
  """
  return await _present(caller, *await item_of(session, caller, item_id, CollectionKind.CALENDAR), key)


@router.put('/{item_id}')
async def update_event(
  *, item_id: uuid.UUID, body: EventUpdate, request: fastapi.Request, session: DbSession, caller: CurrentCaller, key: Key = ''
) -> EventOut:
  """Change an event, or one instance of a series; attendees are told.

  Args:
    item_id: The stored object.
    body: The new fields.
    request: The current request.
    session: The database session.
    caller: The caller.
    key: The instance; '' = the whole object.

  Returns:
    The event.
  """
  item, collection, mask = await item_of(session, caller, item_id, CollectionKind.CALENDAR)
  editor = Editor(session, caller, collection, mask, app_state.settings(request).dav)
  changed = await editor.update(_audited(request, item, collection), body.data(), key=key, etag=body.etag)
  return await _present(caller, changed, collection, mask, key)


@router.delete('/{item_id}', status_code=204)
async def delete_event(
  *, item_id: uuid.UUID, request: fastapi.Request, session: DbSession, caller: CurrentCaller, key: Key = '', etag: str | None = None
) -> None:
  """Delete an event, or one instance of a series; attendees get a cancellation, an organizer a refusal.

  Args:
    item_id: The stored object.
    request: The current request.
    session: The database session.
    caller: The caller.
    key: The instance; '' = the whole object.
    etag: The version the deletion is based on.
  """
  item, collection, mask = await item_of(session, caller, item_id, CollectionKind.CALENDAR)
  editor = Editor(session, caller, collection, mask, app_state.settings(request).dav)
  await editor.delete(_audited(request, item, collection), key=key, etag=etag)


@router.post('/{item_id}/answer')
async def answer_event(item_id: uuid.UUID, body: AnswerIn, request: fastapi.Request, session: DbSession, caller: CurrentCaller) -> EventOut:
  """Answer an invitation; the organizer is told.

  Args:
    item_id: The stored object.
    body: The answer.
    request: The current request.
    session: The database session.
    caller: The caller.

  Returns:
    The event.

  Raises:
    DavError: 422 for something that is not an answer.
  """
  if body.status not in {Answer.ACCEPTED, Answer.TENTATIVE, Answer.DECLINED}:
    raise DavError(422, 'answer with accepted, tentative or declined')
  item, collection, mask = await item_of(session, caller, item_id, CollectionKind.CALENDAR)
  editor = Editor(session, caller, collection, mask, app_state.settings(request).dav)
  changed = await editor.answer(_audited(request, item, collection), body.status, key=body.key)
  return await _present(caller, changed, collection, mask, body.key)
