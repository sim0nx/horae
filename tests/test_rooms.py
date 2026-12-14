"""Rooms and resources with hours: what they answer outside them, and their managers answering for them."""

import fastapi
import httpx2
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.permissions import BuiltinRole
from backend.dav.privileges import LEVEL_PRIVILEGES, AccessLevel
from backend.db.models import BookingPolicy, CollectionKind, DavPrincipal, DavPrincipalKind, GranteeKind, OutsideHours
from backend.services import collections, hours, principals, rooms
from backend.settings import Settings
from tests.conftest import act_as, make_user
from tests.dav import Answer, Dav
from tests.test_caldav import meeting, members, soon

pytestmark = pytest.mark.anyio

CALENDAR = '/dav/calendars/alice/default/'
ROOM = 'blue@rooms.example.org'
# every day 08:00-17:00 UTC
DAYTIME = hours.Hours('UTC', [hours.Slot(day, '08:00', '17:00') for day in range(7)])


async def make_room(db: AsyncSession, settings: Settings, outside: OutsideHours, hours_: hours.Hours | None = DAYTIME) -> DavPrincipal:
  """A room that accepts when free, with hours."""
  room = await principals.create_resource(
    db,
    kind=DavPrincipalKind.ROOM,
    name='blue',
    display_name='Blue room',
    description='',
    email=ROOM,
    booking_policy=BookingPolicy.ACCEPT_FREE,
    outside_hours=outside,
  )
  inbox = (await collections.owned(db, room, CollectionKind.INBOX))[0]
  await hours.store(db, inbox, hours_, settings.dav)
  await db.commit()
  return room


async def answer_of(alice: Dav, name: str) -> str:
  """The room's line in Alice's copy of a meeting."""
  answer: Answer = await alice.get(f'{CALENDAR}{name}.ics')
  return next(line for line in answer.text.replace('\r\n ', '').splitlines() if ROOM in line)


@pytest.mark.parametrize(('outside', 'expected'), [(OutsideHours.ACCEPT, 'ACCEPTED'), (OutsideHours.ASK, 'NEEDS-ACTION'), (OutsideHours.DECLINE, 'DECLINED')])
async def test_a_room_answers_outside_its_hours_as_set(alice: Dav, db: AsyncSession, settings: Settings, outside: OutsideHours, expected: str) -> None:
  await make_room(db, settings, outside)
  await alice.put(f'{CALENDAR}day.ics', meeting('day', guest=ROOM, start=soon(9), end=soon(10)))
  await alice.put(f'{CALENDAR}late.ics', meeting('late', guest=ROOM, start=soon(18), end=soon(19)))
  await alice.put(f'{CALENDAR}clash.ics', meeting('clash', guest=ROOM, start=soon(9, 30), end=soon(11)))

  assert 'PARTSTAT=ACCEPTED' in await answer_of(alice, 'day')  # within the hours and free
  assert f'PARTSTAT={expected}' in await answer_of(alice, 'late')
  assert 'PARTSTAT=DECLINED' in await answer_of(alice, 'clash')  # booked: declined whatever the setting


@pytest.mark.usefixtures('bob')
async def test_a_person_with_hours_answers_themself_outside_them(alice: Dav, db: AsyncSession, settings: Settings) -> None:
  person = await principals.by_name(db, 'bob')
  assert person is not None
  person.booking_policy = BookingPolicy.ACCEPT_FREE
  await hours.store(db, (await collections.owned(db, person, CollectionKind.INBOX))[0], DAYTIME, settings.dav)
  await db.commit()
  await alice.put(f'{CALENDAR}late.ics', meeting('late', start=soon(18), end=soon(19)))
  line = next(line for line in (await alice.get(f'{CALENDAR}late.ics')).text.replace('\r\n ', '').splitlines() if 'bob@' in line)
  assert 'PARTSTAT=NEEDS-ACTION' in line  # neither accepted nor declined: bob decides


async def test_a_manager_answers_for_the_room(app: fastapi.FastAPI, client: httpx2.AsyncClient, alice: Dav, db: AsyncSession, settings: Settings) -> None:
  room = await make_room(db, settings, OutsideHours.ASK)
  manager = await make_user(db, 'carol@example.org', BuiltinRole.USER)
  stranger = await make_user(db, 'dave@example.org', BuiltinRole.USER)
  carol = await principals.by_name(db, 'carol')
  assert carol is not None
  await collections.set_grant(db, room, GranteeKind.PRINCIPAL, carol, LEVEL_PRIVILEGES[AccessLevel.WRITE])
  await db.commit()
  await alice.put(f'{CALENDAR}late.ics', meeting('late', guest=ROOM, start=soon(18), end=soon(19)))

  assert [user.email for user in await rooms.managers(db, room)] == ['carol@example.org']

  act_as(app, stranger)
  assert (await client.get('/api/v1/room-requests')).json() == []
  act_as(app, manager)
  waiting = (await client.get('/api/v1/room-requests')).json()
  assert [(item['room_name'], item['summary'], item['organizer']) for item in waiting] == [('Blue room', 'Meeting', 'mailto:alice@example.org')]

  act_as(app, stranger)
  assert (await client.post(f'/api/v1/room-requests/{waiting[0]["id"]}/answer', json={'accept': True})).status_code == 404
  act_as(app, manager)
  assert (await client.post(f'/api/v1/room-requests/{waiting[0]["id"]}/answer', json={'accept': True})).status_code == 204

  line = await answer_of(alice, 'late')
  assert 'PARTSTAT=ACCEPTED' in line
  # the reply in the organizer's inbox names who gave the answer (RFC 5545 §3.2.18, RFC 5546 §2.1.3)
  replies = [(await alice.get(url)).text.replace('\r\n ', '') for url in await members(alice, '/dav/calendars/alice/inbox/')]
  assert any('METHOD:REPLY' in text and 'SENT-BY="mailto:carol@example.org"' in text for text in replies), replies
  assert (await client.get('/api/v1/room-requests')).json() == []
  assert (await client.post(f'/api/v1/room-requests/{waiting[0]["id"]}/answer', json={'accept': False})).status_code == 404


async def test_without_managers_the_resource_managers_are_asked(db: AsyncSession, settings: Settings) -> None:
  room = await make_room(db, settings, OutsideHours.ASK)
  await make_user(db, 'erin@example.org', BuiltinRole.RESOURCE_MANAGER)
  await make_user(db, 'frank@example.org', BuiltinRole.USER)
  assert [user.email for user in await rooms.managers(db, room)] == ['erin@example.org']


async def test_room_hours_through_the_api(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession, settings: Settings) -> None:
  room = await make_room(db, settings, OutsideHours.ASK, None)
  act_as(app, await make_user(db, 'erin@example.org', BuiltinRole.RESOURCE_MANAGER))
  body = {'timezone': 'Europe/Luxembourg', 'slots': [{'day': 0, 'start': '08:00', 'end': '18:00'}]}
  stored = await client.put(f'/api/v1/principals/{room.id}/hours', json=body)
  assert stored.status_code == 200, stored.text
  assert stored.json() == {'hours': body, 'custom': False}
  assert (await client.get(f'/api/v1/principals/{room.id}/hours')).json()['hours'] == body
  assert (await client.put(f'/api/v1/principals/{room.id}/hours', json={'timezone': 'Nowhere/City', 'slots': []})).status_code == 422
  assert (await client.delete(f'/api/v1/principals/{room.id}/hours')).json() == {'hours': None, 'custom': False}

  act_as(app, await make_user(db, 'frank@example.org', BuiltinRole.USER))
  assert (await client.put(f'/api/v1/principals/{room.id}/hours', json=body)).status_code == 403
  own = await client.put('/api/v1/principals/me/hours', json=body)
  assert own.json()['hours'] == body
