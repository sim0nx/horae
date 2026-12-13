"""The JSON API for calendars and address books: listing, sharing, import and export, principals."""

from typing import Any

import fastapi
import httpx2
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.permissions import BuiltinRole
from backend.db.models import User
from backend.services import groups
from tests.conftest import act_as, make_user
from tests.dav import calendar, card, event

pytestmark = pytest.mark.anyio

API = '/api/v1/collections'
ROOM = {'kind': 'room', 'name': 'blue', 'display_name': 'Blue room', 'email': 'blue@rooms.example.org'}


@pytest.fixture
async def ann(app: fastapi.FastAPI, db: AsyncSession) -> User:
  """A plain user; requests run as this user."""
  user = await make_user(db, 'ann@example.org', BuiltinRole.USER)
  act_as(app, user)
  return user


@pytest.fixture
async def ben(db: AsyncSession) -> User:
  return await make_user(db, 'ben@example.org', BuiltinRole.USER)


async def principal_id(client: httpx2.AsyncClient, name: str) -> str:
  found = (await client.get('/api/v1/principals', params={'q': name})).json()
  return next(str(row['id']) for row in found if row['name'] == name)


async def calendar_of(client: httpx2.AsyncClient) -> str:
  """The id of the caller's own default calendar."""
  return next(str(row['id']) for row in (await client.get(API)).json() if row['is_owner'] and row['is_default'])


@pytest.mark.usefixtures('ann')
async def test_create_change_and_delete(client: httpx2.AsyncClient) -> None:
  initial = (await client.get(API)).json()
  assert [(row['kind'], row['name'], row['access'], row['is_owner']) for row in initial] == [
    ('calendar', 'default', 'manage', True),
    ('addressbook', 'default', 'manage', True),
  ]

  created = await client.post(API, json={'kind': 'calendar', 'display_name': 'Büro & Co', 'color': '#336699', 'timezone': 'Europe/Luxembourg'})
  assert created.status_code == 201
  body = created.json()
  assert (body['timezone'], body['url'].startswith('/dav/calendars/ann/')) == ('Europe/Luxembourg', True)

  changed = (await client.patch(f'{API}/{body["id"]}', json={'display_name': 'Office', 'color': None, 'timezone': '', 'transparent': True})).json()
  assert (changed['display_name'], changed['color'], changed['timezone'], changed['transparent']) == ('Office', None, None, True)
  assert (await client.patch(f'{API}/{body["id"]}', json={'timezone': 'Mars/Base'})).status_code == 422
  assert (await client.post(API, json={'kind': 'inbox', 'display_name': 'X'})).status_code == 422

  assert (await client.delete(f'{API}/{body["id"]}')).status_code == 204
  assert (await client.get(f'{API}/{body["id"]}')).status_code == 404
  assert (await client.delete(f'{API}/{await calendar_of(client)}')).status_code in {403, 409}  # receives invitations


async def test_sharing(app: fastapi.FastAPI, client: httpx2.AsyncClient, ann: User, ben: User) -> None:
  shared = await calendar_of(client)
  ben_id = await principal_id(client, 'ben')
  grant = await client.put(f'{API}/{shared}/grants', json={'grantee_id': ben_id, 'level': 'read'})
  assert (grant.status_code, grant.json()['level']) == (200, 'read')

  act_as(app, ben)
  seen = next(row for row in (await client.get(API)).json() if row['id'] == shared)
  assert (seen['access'], seen['can_write'], seen['can_manage'], seen['bound'], seen['owner']['name']) == ('read', False, False, True, 'ann')
  assert (await client.put(f'{API}/{shared}/grants', json={'grantee_id': ben_id, 'level': 'manage'})).status_code == 403
  assert (await client.delete(f'{API}/{shared}')).status_code == 403
  # an own name and colour, only for Ben
  assert (await client.patch(f'{API}/{shared}', json={'display_name': 'Ann', 'color': '#112233'})).json()['display_name'] == 'Ann'
  assert (await client.patch(f'{API}/{shared}', json={'description': 'x'})).status_code == 403
  assert (await client.delete(f'{API}/{shared}/binding')).status_code == 204
  assert next(row for row in (await client.get(API)).json() if row['id'] == shared)['bound'] is False

  act_as(app, ann)
  assert (await client.get(f'{API}/{shared}')).json()['display_name'] == 'Calendar'
  assert (await client.put(f'{API}/{shared}/grants', json={'grantee_id': ben_id, 'level': 'write'})).status_code == 200
  grants = (await client.get(f'{API}/{shared}/grants')).json()
  assert [(row['grantee']['name'], row['level']) for row in grants] == [('ben', 'write')]
  assert (await client.delete(f'{API}/{shared}/grants/{grants[0]["id"]}')).status_code == 204

  act_as(app, ben)
  assert (await client.get(f'{API}/{shared}')).status_code == 404


@pytest.mark.usefixtures('ann')
async def test_grants_that_make_no_sense(client: httpx2.AsyncClient) -> None:
  shared = await calendar_of(client)
  own = await principal_id(client, 'ann')

  for body in (
    {'grantee_id': own, 'level': 'read'},
    {'level': 'read'},
    {'grantee_kind': 'all', 'level': 'read'},
    {'grantee_kind': 'authenticated', 'grantee_id': own, 'level': 'read'},
    {'grantee_kind': 'authenticated', 'level': 'custom'},
  ):
    assert (await client.put(f'{API}/{shared}/grants', json=body)).status_code == 422, body


async def test_administrators_manage_settings_but_do_not_see_content(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession, ann: User) -> None:
  calendar_id = await calendar_of(client)
  created = await client.post(
    '/api/v1/events', json={'collection_id': calendar_id, 'summary': 'Secret', 'start': '2026-03-02T09:00', 'end': '2026-03-02T10:00', 'timezone': 'UTC'}
  )
  assert created.status_code == 201, created.text
  assert (await client.get(f'{API}/all')).status_code == 403

  act_as(app, await make_user(db, 'root@example.org', BuiltinRole.ADMIN))
  page = (await client.get(f'{API}/all', params={'q': 'ann'})).json()
  assert (page['total'], {row['owner']['name'] for row in page['items']}) == (2, {'ann'})
  assert page['items'][0]['items'] == 0 or page['items'][1]['items'] == 0
  assert (await client.patch(f'{API}/{calendar_id}', json={'description': 'set by the administrator'})).status_code == 200
  assert (await client.get(f'{API}/{calendar_id}/export')).status_code == 404
  assert (await client.get(f'/api/v1/events/{created.json()["item_id"]}')).status_code == 404
  assert ann.email == 'ann@example.org'


@pytest.mark.usefixtures('ann')
async def test_import_and_export(client: httpx2.AsyncClient) -> None:
  calendar_id = await calendar_of(client)
  one, two, bad = (event(uid).split('BEGIN:VEVENT')[1].split('END:VEVENT')[0].strip().splitlines() for uid in ('one', 'two', 'bad'))
  bad = [line for line in bad if not line.startswith('DTSTART')]
  file = calendar(*(line for lines in (one, two, bad) for line in ('BEGIN:VEVENT', *lines, 'END:VEVENT')))

  first = (await client.post(f'{API}/{calendar_id}/import', content=file)).json()
  assert (first['created'], first['updated'], first['failed']) == (2, 0, 1)
  assert first['problems'][0]['uid'] == 'bad'
  again = (await client.post(f'{API}/{calendar_id}/import', content=event('one', summary='New'))).json()
  assert (again['created'], again['updated']) == (0, 1)

  exported = await client.get(f'{API}/{calendar_id}/export')
  assert exported.headers['content-disposition'] == 'attachment; filename="calendar.ics"'
  assert exported.text.count('BEGIN:VEVENT') == 2
  assert exported.text.count('BEGIN:VCALENDAR') == 1
  assert (await client.post(f'{API}/{calendar_id}/import', content=b'\xff\xfe')).status_code == 422
  assert (await client.post(f'{API}/{calendar_id}/import', content='nonsense')).status_code == 422

  book = next(row['id'] for row in (await client.get(API, params={'kind': 'addressbook'})).json())
  cards = card('a', 'Ann') + card('b', 'Ben').replace('UID:b\r\n', '')
  assert (await client.post(f'{API}/{book}/import', content=cards)).json()['created'] == 2


async def test_rooms_need_the_permission(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession, ann: User) -> None:
  assert (await client.post('/api/v1/principals', json=ROOM)).status_code == 403

  act_as(app, await make_user(db, 'facility@example.org', BuiltinRole.RESOURCE_MANAGER))
  room = await client.post('/api/v1/principals', json=ROOM)
  assert (room.status_code, room.json()['booking_policy']) == (201, 'accept-free')
  room_id = room.json()['id']
  assert (await client.post('/api/v1/principals', json=ROOM)).status_code == 409
  assert (await client.post('/api/v1/principals', json=ROOM | {'kind': 'user', 'name': 'x', 'email': 'x@example.org'})).status_code == 422
  assert (await client.patch(f'/api/v1/principals/{room_id}', json={'display_name': 'Blau'})).json()['display_name'] == 'Blau'
  grants = (await client.get(f'/api/v1/principals/{room_id}/grants')).json()
  assert [(row['grantee_kind'], row['level']) for row in grants] == [('authenticated', 'free-busy')]
  assert (await client.patch(f'/api/v1/principals/{await principal_id(client, "ann")}', json={'display_name': 'X'})).status_code == 404

  act_as(app, ann)
  assert (await client.patch(f'/api/v1/principals/{room_id}', json={'display_name': 'X'})).status_code == 403
  busy = await client.get(
    '/api/v1/events/freebusy', params={'email': [ROOM['email'], 'x@example.org'], 'start': '2026-03-02T00:00:00Z', 'end': '2026-03-03T00:00:00Z'}
  )
  assert [(row['known'], row['busy']) for row in busy.json()] == [(True, []), (False, [])]


async def test_collections_of_a_group(client: httpx2.AsyncClient, db: AsyncSession, ann: User) -> None:
  group = await groups.create_group(db, name='team', description='')
  await db.commit()
  team = await principal_id(client, 'team')
  body = {'kind': 'calendar', 'display_name': 'Team', 'owner_id': team}
  assert (await client.post(API, json=body)).status_code == 403

  await groups.add_member(db, group, user_id=ann.id)
  await db.commit()
  created = await client.post(API, json=body)
  assert (created.status_code, created.json()['can_write'], created.json()['is_owner']) == (201, True, False)
  assert (await client.get('/api/v1/principals/me')).json()['groups'][0]['name'] == 'team'


async def test_members_find_the_calendars_of_their_group_on_their_devices(
  app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession, ben: User
) -> None:
  admin = await make_user(db, 'admin@example.org', BuiltinRole.ADMIN)
  act_as(app, admin)
  created = await client.post('/api/v1/groups', json={'name': 'team', 'calendar': 'Team'})
  assert created.status_code == 201
  group = created.json()
  assert [row['display_name'] for row in group['collections']] == ['Team']
  member = await client.post(f'/api/v1/groups/{group["id"]}/members', json={'user_id': str(ben.id)})
  assert member.status_code == 201
  # an admin who is no member can add another one
  later = await client.post(API, json={'kind': 'addressbook', 'display_name': 'Customers', 'owner_id': group['principal_id']})
  assert later.status_code == 201

  def bound(rows: list[dict[str, Any]]) -> dict[str, bool]:
    return {row['display_name']: row['bound'] for row in rows if not row['is_owner']}

  act_as(app, ben)
  assert bound((await client.get(API)).json()) == {'Team': True, 'Customers': True}

  # hidden by the member: stays hidden
  first = group['collections'][0]['id']
  assert (await client.delete(f'{API}/{first}/binding')).status_code == 204
  assert bound((await client.get(API)).json()) == {'Team': False, 'Customers': True}

  # the first calendar of a group can be deleted: groups get no invitations
  act_as(app, admin)
  assert (await client.delete(f'{API}/{first}')).status_code == 204

  # nothing is left of it after leaving the group
  assert (await client.delete(f'/api/v1/groups/{group["id"]}/members/{member.json()["id"]}')).status_code == 204
  act_as(app, ben)
  assert bound((await client.get(API)).json()) == {}


async def test_access_to_everything(app: fastapi.FastAPI, client: httpx2.AsyncClient, ann: User, ben: User) -> None:
  me = (await client.get('/api/v1/principals/me')).json()
  put = await client.put(f'/api/v1/principals/{me["id"]}/grants', json={'grantee_id': await principal_id(client, 'ben'), 'level': 'read'})
  assert put.status_code == 200
  act_as(app, ben)
  assert {row['owner']['name'] for row in (await client.get(API)).json()} == {'ann', 'ben'}
  assert (await client.get(f'/api/v1/principals/{me["id"]}/grants')).status_code == 403

  act_as(app, ann)
  assert (await client.delete(f'/api/v1/principals/{me["id"]}/grants/{put.json()["id"]}')).status_code == 204
  act_as(app, ben)
  assert {row['owner']['name'] for row in (await client.get(API)).json()} == {'ben'}


@pytest.mark.usefixtures('ann')
async def test_withdrawing_access_for_everybody_still_lets_them_invite(client: httpx2.AsyncClient) -> None:
  me = (await client.get('/api/v1/principals/me')).json()
  url = f'/api/v1/principals/{me["id"]}/grants'
  assert [row['privileges'] for row in (await client.get(url)).json()] == [['schedule-deliver']]

  shared = (await client.put(url, json={'grantee_kind': 'authenticated', 'level': 'read'})).json()
  assert shared['level'] == 'read'
  assert (await client.delete(f'{url}/{shared["id"]}')).status_code == 204

  assert [row['privileges'] for row in (await client.get(url)).json()] == [['schedule-deliver']]


async def test_free_busy_does_not_include_address_books(app: fastapi.FastAPI, client: httpx2.AsyncClient, ann: User, ben: User) -> None:
  me = (await client.get('/api/v1/principals/me')).json()
  everything = {'grantee_id': await principal_id(client, 'ben'), 'level': 'free-busy'}
  assert (await client.put(f'/api/v1/principals/{me["id"]}/grants', json=everything)).status_code == 200
  book = next(row['id'] for row in (await client.get(API)).json() if row['kind'] == 'addressbook')
  assert (await client.put(f'{API}/{book}/grants', json=everything)).status_code == 422
  assert [row['level'] for row in (await client.get(f'{API}/{book}/grants')).json()] == []

  act_as(app, ben)
  shared = [(row['kind'], row['access']) for row in (await client.get(API)).json() if not row['is_owner']]
  assert shared == [('calendar', 'free-busy')]
  assert (await client.get(f'{API}/{book}')).status_code == 404

  # reading everything still includes it
  act_as(app, ann)
  assert (await client.put(f'/api/v1/principals/{me["id"]}/grants', json=everything | {'level': 'read'})).status_code == 200
  act_as(app, ben)
  assert {row['kind'] for row in (await client.get(API)).json() if not row['is_owner']} == {'calendar', 'addressbook'}


async def test_the_list_of_all_collections_is_filtered_and_sorted(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession, ann: User) -> None:
  act_as(app, ann)
  mine = await calendar_of(client)
  assert (await client.post(f'{API}/{mine}/import', content=event('a'))).json()['created'] == 1
  act_as(app, await make_user(db, 'zoe@example.org', BuiltinRole.ADMIN))

  async def rows(**query: str) -> list[dict[str, Any]]:
    answer = await client.get(f'{API}/all', params=query)
    assert answer.status_code == 200, answer.text
    return [dict(row) for row in answer.json()['items']]

  assert {row['kind'] for row in await rows(kind='addressbook')} == {'addressbook'}
  assert [row['kind'] for row in await rows(sort='kind', descending='true')] == ['addressbook', 'addressbook', 'calendar', 'calendar']
  assert [row['items'] for row in await rows(sort='items', descending='true')] == [1, 0, 0, 0]
  assert (await rows(sort='items'))[-1]['id'] == mine
  assert [row['owner']['name'] for row in await rows(sort='owner', descending='true')] == ['zoe', 'zoe', 'ann', 'ann']
  changed = [row['updated_at'] for row in await rows(sort='updated_at')]
  assert changed == sorted(changed)
  names = [row['display_name'] for row in await rows(sort='display_name')]
  assert names == sorted(names)
  assert (await client.get(f'{API}/all', params={'sort': 'password'})).status_code == 422
