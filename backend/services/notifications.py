"""Mail to people about things that wait for them: requests to rooms they manage."""

import datetime as dt
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import BookingPolicy, Collection, DavPrincipal, Item
from backend.ical import times
from backend.services import collections, mail, rooms
from backend.settings import Settings

ROOM_REQUEST = 'room-request'


async def room_request(session: AsyncSession, room: DavPrincipal, item: Item) -> None:
  """Tell the managers of a room that a request waits for them (if mail is switched on).

  Args:
    session: The session of the request that delivered the meeting.
    room: The room.
    item: The room's copy of the meeting.
  """
  if not await mail.is_enabled(session):
    return
  for user in await rooms.managers(session, room):
    await mail.enqueue(session, ROOM_REQUEST, user.email, {'item_id': str(item.id)})


def _when(start: dt.datetime, end: dt.datetime, zone: dt.tzinfo) -> str:
  first, last = start.astimezone(zone), end.astimezone(zone)
  same_day = first.date() == last.date()
  return f'{first:%A %d %B %Y, %H:%M} to {last:%H:%M}' if same_day else f'{first:%A %d %B %Y, %H:%M} to {last:%A %d %B %Y, %H:%M}'


async def _compose_room_request(session: AsyncSession, settings: Settings, payload: dict[str, Any]) -> tuple[str, str] | None:
  if settings.server.public_url is None:
    raise mail.MailError('server.public_url is not set: the mail would have no link')
  item = await session.get(Item, uuid.UUID(str(payload.get('item_id'))))
  calendar = await session.get(Collection, item.collection_id) if item is not None else None
  if item is None or calendar is None:
    return None
  room = calendar.owner
  found = await rooms.describe(item, room)
  if found is None:
    return None  # answered meanwhile, or in the past
  default = await collections.default_calendar(session, room)
  zone = times.timezone_of(default.timezone if default is not None else None)
  who = f'{found.organizer_name} ({found.organizer.removeprefix("mailto:")})' if found.organizer_name else found.organizer.removeprefix('mailto:')
  why = (
    'The room leaves every answer to its managers.'
    if room.booking_policy == BookingPolicy.MANUAL
    else 'It is outside the hours of the room, so it waits for one of its managers.'
  )
  link = f'{settings.server.public_url.rstrip("/")}/rooms/requests?request={found.item_id}'
  lines = [
    f'{who} asks for {found.room_name}:',
    '',
    f'  {found.summary or "(no title)"}',
    f'  {_when(found.start, found.end, zone)} ({getattr(zone, "key", str(zone))}){", repeats" if found.recurring else ""}',
    '',
    why,
    f'Accept or decline it here: {link}',
    '',
    f'You receive this because you manage {found.room_name}.',
  ]
  return f'{found.room_name}: {found.summary or "request"}', '\n'.join(lines) + '\n'


mail.COMPOSERS[ROOM_REQUEST] = _compose_room_request
