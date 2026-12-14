"""Requests to rooms and resources that wait for a person: outside the room's hours with `outside_hours = ask`.

No standard defines when a server answers for a room (RFC 7953 §6, RFC 6638); what the standards do fix is kept:
the request stays NEEDS-ACTION until somebody answers (RFC 5546 §2.1.1), and whoever answers for the room is named with
SENT-BY (RFC 5545 §3.2.18, RFC 5546 §2.1.3). The answer then goes to the organizer as any reply does.
"""

import uuid

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.problems import Problem
from backend.auth.permissions import GlobalPermission
from backend.auth.principal import Principal
from backend.dav.privileges import Privilege
from backend.db.base import utcnow
from backend.db.models import (
  Collection,
  CollectionKind,
  DavPrincipal,
  Item,
)
from backend.ical import calendar as ical
from backend.ical import contentlines, itip
from backend.services import access, collections, compute, items, scheduling
from backend.services.access import Caller
from backend.services.rooms import ROOM_KINDS, PendingRequest, describe_all, is_pending, room_address
from backend.settings import DavSettings


async def can_answer(session: AsyncSession, caller: Caller, principal: Principal, calendar: Collection) -> bool:
  """Whether somebody may answer for the room that owns a calendar.

  Args:
    session: The database session.
    caller: Who asks.
    principal: Their account (global permissions).
    calendar: A calendar of the room.

  Returns:
    True for whoever may write to it, and for `resource.manage` and `collection.manage`.
  """
  room = calendar.owner
  if room.kind not in ROOM_KINDS:
    return False
  if principal.has(GlobalPermission.COLLECTION_MANAGE) or principal.has(GlobalPermission.RESOURCE_MANAGE):
    return True
  return bool(await access.privileges_on(session, caller, calendar) & Privilege.WRITE_CONTENT)


async def pending(session: AsyncSession, caller: Caller, principal: Principal) -> list[PendingRequest]:
  """Requests waiting in the rooms somebody may answer for, the next first.

  Args:
    session: The database session.
    caller: Who asks.
    principal: Their account.

  Returns:
    The requests.
  """
  now = utcnow()
  rooms = (await session.scalars(sa.select(DavPrincipal).where(DavPrincipal.kind.in_(ROOM_KINDS)))).all()
  result: list[PendingRequest] = []
  for room in rooms:
    address = room_address(room)
    if address is None:
      continue
    for calendar in await collections.owned(session, room, CollectionKind.CALENDAR):
      if not await can_answer(session, caller, principal, calendar):
        continue
      conditions = (Item.collection_id == calendar.id, Item.schedule_tag.is_not(None), sa.or_(Item.last_end.is_(None), Item.last_end >= now))
      async for part in items.in_parts(session, *conditions):
        result += await compute.run(describe_all, [(item.id, item.data) for item in part], (room.id, room.display_name), address, now)
  return sorted(result, key=lambda request: request.start)


def _answered(data: str, address: str, partstat: str, sender: str) -> str:
  tree = ical.parse_tree(data)
  for component in ical.main_components(tree):
    prop = itip.attendee(component, address)
    if prop is not None:
      prop.params['PARTSTAT'] = [partstat]
      prop.params['SENT-BY'] = [sender]  # RFC 5545 §3.2.18: who answered for the room
      prop.params.pop('RSVP', None)
  return contentlines.serialize(tree)


async def answer(session: AsyncSession, caller: Caller, principal: Principal, item_id: uuid.UUID, *, accept: bool, settings: DavSettings) -> None:
  """Accept or decline a waiting request for a room; the organizer receives the reply.

  Args:
    session: The database session.
    caller: Who answers.
    principal: Their account.
    item_id: The room's copy of the meeting.
    accept: Accept, or decline.
    settings: DAV settings.

  Raises:
    Problem: 404 unless it is a waiting request of a room the caller may answer for, 422 without an own address.
  """
  item = await session.get(Item, item_id)
  calendar = await session.get(Collection, item.collection_id) if item is not None else None
  if item is None or calendar is None or not await can_answer(session, caller, principal, calendar):
    raise Problem(404, 'Request not found')
  room = calendar.owner
  address = room_address(room)
  if address is None or not is_pending(ical.parse_tree(item.data), address):
    raise Problem(404, 'Request not found', 'it was answered already')
  if caller.principal.email is None:
    raise Problem(422, 'Unprocessable', 'an answer names who gave it: your account needs an e-mail address')
  data = await compute.run(_answered, item.data, address, 'ACCEPTED' if accept else 'DECLINED', f'mailto:{caller.principal.email.lower()}')
  seq = await items.lock_collection(session, calendar)
  await scheduling.save(session, calendar, item.name, data, seq=seq, settings=settings, existing=item)
