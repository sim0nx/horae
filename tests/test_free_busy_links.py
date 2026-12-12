"""The free/busy address an owner can switch on for a calendar, on a server that allows it (`dav.public_free_busy`)."""

import datetime as dt

import fastapi
import httpx2
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.base import utcnow
from backend.db.models import UserStatus
from backend.settings import Settings
from tests.conftest import act_as, make_user

pytestmark = pytest.mark.anyio


@pytest.fixture
def settings(settings: Settings) -> Settings:
  return settings.model_copy(update={'dav': settings.dav.model_copy(update={'public_free_busy': True})})


async def _calendar_with_event(client: httpx2.AsyncClient) -> str:
  rows = (await client.get('/api/v1/collections', params={'kind': 'calendar'})).json()
  soon = (utcnow() + dt.timedelta(days=2)).strftime('%Y-%m-%d')
  body = {'collection_id': rows[0]['id'], 'summary': 'Secret', 'location': 'Hideout', 'start': f'{soon}T09:00', 'end': f'{soon}T10:00', 'timezone': 'UTC'}
  assert (await client.post('/api/v1/events', json=body)).status_code == 201
  return f'/api/v1/collections/{rows[0]["id"]}/free-busy-link'


async def test_an_owner_publishes_busy_times(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession) -> None:
  ann, ben = await make_user(db, 'ann@example.org'), await make_user(db, 'ben@example.org')
  act_as(app, ann)
  link = await _calendar_with_event(client)
  assert (await client.get(link)).json() == {'enabled': False, 'created_at': None, 'url': None}

  first = (await client.put(link)).json()['url']
  second = (await client.put(link)).json()['url']
  assert (await client.get(link)).json()['url'] is None  # shown only once

  act_as(app, None)
  assert (await client.get(first)).status_code == 404
  shown = await client.get(second)
  assert shown.status_code == 200
  assert shown.text.count('FREEBUSY:') == 1
  assert 'T090000Z/' in shown.text
  assert not [word for word in ('Secret', 'Hideout', 'ann', 'Ann', 'ORGANIZER', 'SUMMARY') if word in shown.text]
  assert (shown.headers['cache-control'], shown.headers['x-robots-tag']) == ('no-store', 'noindex, nofollow')
  assert (await client.get('/dav/calendars/ann/default/')).status_code == 401

  # sharing the calendar, even with the right to manage it, does not let others publish it
  act_as(app, ann)
  collection = link.removesuffix('/free-busy-link')
  other = (await client.get('/api/v1/principals', params={'q': 'ben'})).json()[0]['id']
  assert (await client.put(f'{collection}/grants', json={'grantee_id': other, 'level': 'manage'})).status_code == 200
  act_as(app, ben)
  assert [(await client.request(method, link)).status_code for method in ('GET', 'PUT', 'DELETE')] == [403, 403, 403]

  ann.status = UserStatus.BLOCKED
  await db.commit()
  assert (await client.get(second)).status_code == 404
  ann.status = UserStatus.ACTIVE
  await db.commit()
  act_as(app, ann)
  assert (await client.delete(link)).status_code == 204
  assert (await client.get(second)).status_code == 404
