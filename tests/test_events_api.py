"""The JSON API for events and contacts."""

from typing import Any

import fastapi
import httpx2
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.permissions import BuiltinRole
from backend.db.models import User
from tests.conftest import act_as, make_user
from tests.dav import card, event
from tests.test_caldav import series

pytestmark = pytest.mark.anyio

EVENTS = '/api/v1/events'
CONTACTS = '/api/v1/contacts'
MARCH = {'start': '2026-03-01T00:00:00Z', 'end': '2026-04-30T00:00:00Z'}


@pytest.fixture(autouse=True)
async def ann(app: fastapi.FastAPI, db: AsyncSession) -> User:
  user = await make_user(db, 'ann@example.org', BuiltinRole.USER)
  act_as(app, user)
  return user


async def default(client: httpx2.AsyncClient, kind: str = 'calendar') -> str:
  return str((await client.get('/api/v1/collections', params={'kind': kind})).json()[0]['id'])


async def create(client: httpx2.AsyncClient, **fields: Any) -> dict[str, Any]:
  body = {'collection_id': await default(client), 'summary': 'Standup', 'start': '2026-03-23T10:00', 'end': '2026-03-23T10:30', 'timezone': 'Europe/Luxembourg'}
  response = await client.post(EVENTS, json=body | fields)
  assert response.status_code == 201, response.text
  created: dict[str, Any] = response.json()
  return created


def fields_of(shown: dict[str, Any], **changes: Any) -> dict[str, Any]:
  """The body of an update from an event as shown."""
  read_only = {'item_id', 'collection_id', 'key', 'recurring', 'reduced', 'can_edit', 'can_answer', 'role', 'answer', 'organizer'}
  body = {name: value for name, value in shown.items() if name not in read_only}
  body['attendees'] = [{name: row[name] for name in ('email', 'name', 'optional')} for row in shown['attendees']]
  return body | changes


async def test_create_read_change_delete(client: httpx2.AsyncClient) -> None:
  created = await create(client, location='Room 1', description='Line 1\nLine, 2; done', categories=['a', 'b'], alarms=[15], visibility='private')
  url = f'{EVENTS}/{created["item_id"]}'
  shown = (await client.get(url)).json()
  assert shown == created
  assert (shown['start'], shown['timezone'], shown['description'], shown['alarms']) == (
    '2026-03-23T10:00:00',
    'Europe/Luxembourg',
    'Line 1\nLine, 2; done',
    [15],
  )

  changed = await client.put(url, json=fields_of(shown, summary='Daily', end='2026-03-23T11:00'))
  assert (changed.json()['summary'], changed.json()['end'], changed.json()['categories']) == ('Daily', '2026-03-23T11:00:00', ['a', 'b'])
  stale = await client.put(url, json=fields_of(shown, summary='Late'))
  assert stale.status_code == 412

  listed = (await client.get(EVENTS, params=MARCH)).json()
  assert [(row['summary'], row['start'], row['end'], row['recurring']) for row in listed] == [
    ('Daily', '2026-03-23T09:00:00+00:00', '2026-03-23T10:00:00+00:00', False)
  ]
  assert (await client.delete(url)).status_code == 204
  assert (await client.get(EVENTS, params=MARCH)).json() == []


async def test_a_series_and_its_instances(client: httpx2.AsyncClient) -> None:
  created = await create(client, rrule='FREQ=WEEKLY;COUNT=3')
  url = f'{EVENTS}/{created["item_id"]}'
  listed = (await client.get(EVENTS, params=MARCH)).json()
  assert [row['start'] for row in listed] == ['2026-03-23T09:00:00+00:00', '2026-03-30T08:00:00+00:00', '2026-04-06T08:00:00+00:00']  # 10:00 all year

  second = listed[1]['key']
  shown = (await client.get(url, params={'key': second})).json()
  assert shown['start'] == '2026-03-30T10:00:00'
  moved = await client.put(url, params={'key': second}, json=fields_of(shown, summary='Moved', start='2026-03-31T10:00', end='2026-03-31T10:30'))
  assert moved.status_code == 200, moved.text
  assert (await client.delete(url, params={'key': listed[2]['key']})).status_code == 204

  listed = (await client.get(EVENTS, params=MARCH)).json()
  assert [(row['summary'], row['start']) for row in listed] == [('Standup', '2026-03-23T09:00:00+00:00'), ('Moved', '2026-03-31T08:00:00+00:00')]
  assert (await client.get(url, params={'key': '20300101T000000Z'})).status_code == 404


async def test_all_day_events(client: httpx2.AsyncClient) -> None:
  created = await create(client, all_day=True, start='2026-03-10', end='2026-03-12', timezone=None)
  assert (created['all_day'], created['start'], created['end']) == (True, '2026-03-10', '2026-03-12')

  listed = (await client.get(EVENTS, params=MARCH)).json()
  assert (listed[0]['all_day'], listed[0]['start'], listed[0]['end']) == (True, '2026-03-10', '2026-03-12')


@pytest.mark.parametrize(
  'fields',
  [
    {'end': '2026-03-23T09:00'},
    {'start': 'tomorrow'},
    {'start': '2026-03-23T10:00Z'},
    {'timezone': 'Mars/Base'},
    {'rrule': 'FREQ=SOMETIMES'},
    {'all_day': True},
    {'attendees': [{'email': 'nobody'}]},
    {'unknown': 1},
  ],
)
async def test_invalid_events(client: httpx2.AsyncClient, fields: dict[str, Any]) -> None:
  body = {'collection_id': await default(client), 'summary': 'X', 'start': '2026-03-23T10:00', 'end': '2026-03-23T10:30', 'timezone': 'UTC'}

  assert (await client.post(EVENTS, json=body | fields)).status_code in {403, 422}


async def test_windows_are_limited(client: httpx2.AsyncClient) -> None:
  for window in ({'start': '2026-01-01T00:00:00Z', 'end': '2029-01-01T00:00:00Z'}, {'start': '2026-01-01T00:00:00', 'end': '2026-01-02T00:00:00'}):
    assert (await client.get(EVENTS, params=window)).status_code == 422


async def test_events_of_other_clients_keep_unknown_properties(client: httpx2.AsyncClient) -> None:
  calendar_id = await default(client)
  await client.post(f'/api/v1/collections/{calendar_id}/import', content=series('weekly', 'X-CUSTOM:kept'))
  row = (await client.get(EVENTS, params=MARCH)).json()[0]
  url = f'{EVENTS}/{row["item_id"]}'
  shown = (await client.get(url)).json()
  assert shown['rrule'] == 'FREQ=WEEKLY;COUNT=5'

  assert (await client.put(url, json=fields_of(shown, summary='Changed'))).status_code == 200

  exported = (await client.get(f'/api/v1/collections/{calendar_id}/export')).text
  assert exported.count('X-CUSTOM:kept') == 2
  assert 'SUMMARY:Moved' in exported  # changed instances stay when the series keeps its times
  assert 'EXDATE' in exported


async def test_invitations(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession, ann: User) -> None:
  ben = await make_user(db, 'ben@example.org', BuiltinRole.USER)
  meeting = await create(client, attendees=[{'email': 'ben@example.org', 'name': 'Ben'}])
  assert (meeting['role'], meeting['organizer']['email']) == ('organizer', 'ann@example.org')

  act_as(app, ben)
  row = (await client.get(EVENTS, params=MARCH)).json()[0]
  assert (row['role'], row['answer']) == ('attendee', 'needs-action')
  url = f'{EVENTS}/{row["item_id"]}'
  shown = (await client.get(url)).json()
  assert (shown['can_edit'], shown['can_answer']) == (False, True)
  assert (await client.post(f'{url}/answer', json={'status': 'accepted'})).json()['answer'] == 'accepted'
  assert (await client.post(f'{url}/answer', json={'status': 'delegated'})).status_code == 422
  assert (await client.put(url, json=fields_of(shown, start='2026-03-23T08:00'))).status_code in {403, 412}

  act_as(app, ann)
  shown = (await client.get(f'{EVENTS}/{meeting["item_id"]}')).json()
  assert next(row for row in shown['attendees'] if row['email'] == 'ben@example.org')['status'] == 'accepted'
  busy = await client.get(f'{EVENTS}/freebusy', params=MARCH | {'email': 'ann@example.org'})
  assert busy.json()[0]['busy'] == [{'start': '2026-03-23T09:00:00Z', 'end': '2026-03-23T09:30:00Z', 'type': 'BUSY'}]


async def test_contacts(client: httpx2.AsyncClient) -> None:
  book = await default(client, 'addressbook')
  body = {
    'collection_id': book,
    'given_name': 'Zoé',
    'family_name': 'Weber; Sons',
    'emails': [{'value': 'zoe@example.org', 'type': 'work'}],
    'phones': [{'value': '+352 1', 'type': 'cell'}],
    'addresses': [{'type': 'home', 'street': '1, Rue', 'city': 'Lëtzebuerg', 'country': 'LU'}],
    'birthday': '1980-02-29',
    'note': 'a\nb',
    'categories': ['friends'],
  }
  created = await client.post(CONTACTS, json=body)
  assert created.status_code == 201, created.text
  shown = created.json()
  assert (shown['full_name'], shown['family_name'], shown['birthday'], shown['note']) == ('Zoé Weber; Sons', 'Weber; Sons', '1980-02-29', 'a\nb')
  assert shown['addresses'][0] == {'type': 'home', 'street': '1, Rue', 'city': 'Lëtzebuerg', 'region': '', 'postal_code': '', 'country': 'LU'}

  await client.post(
    f'/api/v1/collections/{book}/import', content=card('x', 'Xavier', 'X-SKYPE:xav', 'TEL;TYPE=CELL:1', 'PHOTO;VALUE=uri:https://example.org/p.jpg')
  )
  page = (await client.get(CONTACTS)).json()
  assert (page['total'], [row['full_name'] for row in page['items']]) == (2, ['Xavier', 'Zoé Weber; Sons'])
  assert (await client.get(CONTACTS, params={'q': 'ZOE@'})).json()['total'] == 1

  url = f'{CONTACTS}/{page["items"][0]["item_id"]}'
  xavier = (await client.get(url)).json()
  assert xavier['photo'] is None  # pictures elsewhere are not loaded: they would tell that the contact was opened
  update = {name: value for name, value in xavier.items() if name not in {'item_id', 'collection_id', 'can_edit', 'photo', 'updated_at'}}
  assert (await client.put(url, json=update | {'title': 'Boss'})).json()['title'] == 'Boss'
  assert (await client.put(url, json=update | {'title': 'Late'})).status_code == 412
  exported = (await client.get(f'/api/v1/collections/{book}/export')).text
  assert 'X-SKYPE:xav' in exported
  assert 'https://example.org/p.jpg' in exported

  assert (await client.delete(url)).status_code == 204
  assert (await client.get(url)).status_code == 404
  assert (await client.post(CONTACTS, json={'collection_id': book})).status_code == 422  # without any name


async def test_statistics_are_for_admins(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession) -> None:
  await client.post(f'/api/v1/collections/{await default(client)}/import', content=event('a'))
  assert (await client.get('/api/v1/statistics')).status_code == 403

  act_as(app, await make_user(db, 'root@example.org', BuiltinRole.ADMIN))
  numbers = (await client.get('/api/v1/statistics')).json()

  assert (numbers['users'], numbers['calendars'], numbers['addressbooks'], numbers['events'], numbers['contacts']) == (2, 2, 2, 1, 0)
