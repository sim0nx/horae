"""Rooms and resources: their address, who manages them, the meetings they have not answered."""

import dataclasses
import datetime as dt
import uuid

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.permissions import GlobalPermission
from backend.dav.privileges import Privilege
from backend.db.base import utcnow
from backend.db.models import Collection, DavPrincipal, DavPrincipalKind, Grant, GranteeKind, GroupMember, Item, RolePermission, User, UserRole, UserStatus
from backend.ical import calendar as ical
from backend.ical import itip
from backend.ical.contentlines import Component
from backend.services import compute

ROOM_KINDS = frozenset({DavPrincipalKind.ROOM, DavPrincipalKind.RESOURCE})
# how far ahead pending requests are listed and looked for
HORIZON = dt.timedelta(days=400)


@dataclasses.dataclass(frozen=True, slots=True)
class PendingRequest:
  """A request a room has not answered.

  Attributes:
    item_id: The object in the room's calendar.
    room_id: The room.
    room_name: Its display name.
    summary: What for.
    start: The next instance (UTC).
    end: Its end.
    organizer: Address of the organizer.
    organizer_name: Their name, if the request carries one.
    recurring: Whether the meeting repeats.
  """

  item_id: uuid.UUID
  room_id: uuid.UUID
  room_name: str
  summary: str
  start: dt.datetime
  end: dt.datetime
  organizer: str
  organizer_name: str
  recurring: bool


def room_address(room: DavPrincipal) -> str | None:
  """The calendar user address of a room.

  Args:
    room: The room.

  Returns:
    `mailto:` and its address, or None without one.
  """
  return f'mailto:{room.email.lower()}' if room.email is not None else None


def is_pending(tree: Component, address: str) -> bool:
  """Whether the room has not answered a meeting (NEEDS-ACTION, or no PARTSTAT at all, its default).

  Args:
    tree: The room's copy.
    address: The room's address.

  Returns:
    True if any part of the meeting waits for an answer.
  """
  found = [prop for component in ical.main_components(tree) if (prop := itip.attendee(component, address)) is not None]
  return any((prop.param('PARTSTAT') or 'NEEDS-ACTION').upper() == 'NEEDS-ACTION' for prop in found)


async def managers(session: AsyncSession, room: DavPrincipal) -> list[User]:
  """The people to notify about a request to a room.

  Whoever has write access to the room (everything it owns or one of its calendars), directly or through a group;
  without anybody, the holders of `resource.manage`. Access granted to every account does not count: it would
  notify everybody.

  Args:
    session: The database session.
    room: The room.

  Returns:
    Active users, each once.
  """
  calendars = sa.select(Collection.id).where(Collection.owner_id == room.id)
  grants = (
    await session.scalars(
      sa.select(Grant).where(
        sa.or_(Grant.owner_id == room.id, Grant.collection_id.in_(calendars)),
        Grant.grantee_kind == GranteeKind.PRINCIPAL,
        Grant.privileges.op('&')(int(Privilege.WRITE_CONTENT)) != 0,
      )
    )
  ).all()
  user_ids = {grant.grantee.user_id for grant in grants if grant.grantee is not None and grant.grantee.user_id is not None}
  groups = [grant.grantee.group_id for grant in grants if grant.grantee is not None and grant.grantee.group_id is not None]
  if groups:
    user_ids |= set((await session.scalars(sa.select(GroupMember.user_id).where(GroupMember.group_id.in_(groups), GroupMember.user_id.is_not(None)))).all())
  query = sa.select(User).where(User.status == UserStatus.ACTIVE)
  if user_ids:
    found = (await session.scalars(query.where(User.id.in_(user_ids)))).all()
  else:
    holders = (
      sa.select(UserRole.user_id)
      .join(RolePermission, RolePermission.role_id == UserRole.role_id)
      .where(RolePermission.permission.in_([GlobalPermission.RESOURCE_MANAGE, GlobalPermission.ADMIN]))
    )
    found = (await session.scalars(query.where(User.id.in_(holders)))).all()
  return sorted({user.id: user for user in found}.values(), key=lambda user: user.email)


def describe_all(rows: list[tuple[uuid.UUID, str]], room: tuple[uuid.UUID, str], address: str, now: dt.datetime) -> list[PendingRequest]:
  """The waiting requests among some objects of a room's calendar (in a calculation thread: plain data only).

  Args:
    rows: Id and data of each object.
    room: Id and name of the room.
    address: The room's address.
    now: The present.

  Returns:
    The requests that wait for an answer and still take place.
  """
  return [found for item_id, data in rows if (found := _describe(item_id, room, data, address, now)) is not None]


def _describe(item_id: uuid.UUID, room: tuple[uuid.UUID, str], data: str, address: str, now: dt.datetime) -> PendingRequest | None:
  tree = ical.parse_tree(data)
  if not is_pending(tree, address):
    return None
  found = ical.instances(tree, now, now + HORIZON, limit=1, cut=True)
  if not found:
    return None
  master = ical.master_of(tree)
  organizer = master.get('ORGANIZER')
  return PendingRequest(
    item_id=item_id,
    room_id=room[0],
    room_name=room[1],
    summary=master.value('SUMMARY'),
    start=found[0].start,
    end=found[0].end,
    organizer=organizer.value if organizer is not None else '',
    organizer_name=(organizer.param('CN') or '') if organizer is not None else '',
    recurring=ical.is_recurring(tree),
  )


async def describe(item: Item, room: DavPrincipal) -> PendingRequest | None:
  """A request in a room's calendar, if it is still waiting.

  Args:
    item: The room's copy.
    room: The room.

  Returns:
    The request, or None if it was answered or lies in the past.
  """
  address = room_address(room)
  if address is None or item.schedule_tag is None:
    return None
  return await compute.run(_describe, item.id, (room.id, room.display_name), item.data, address, utcnow())  # plain data only
