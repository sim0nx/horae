"""Nothing of the calendars and contacts can be reached without an account: no public calendars, no secret links.

Visitors get the login page. The one exception, the free/busy address an owner can switch on, needs a server setting (`test_free_busy_links.py`). These tests look at the server from outside; `test_route_matrix.py` covers the JSON API.
"""

import fastapi
import httpx2
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dav import METHODS
from backend.db.models import GranteeKind
from backend.services import collections, principals
from tests.conftest import act_as, make_key, make_user
from tests.dav import Dav, event

pytestmark = pytest.mark.anyio

CALENDAR = '/dav/calendars/alice/default/'
URLS = (
  '/dav',
  '/dav/',
  '/dav/principals/',
  '/dav/principals/alice/',
  '/dav/calendars/',
  '/dav/calendars/alice/',
  CALENDAR,
  f'{CALENDAR}a.ics',
  '/dav/calendars/alice/inbox/',
  '/dav/calendars/alice/outbox/',
  '/dav/addressbooks/alice/default/',
  '/dav/calendars/nobody/default/',
  '/dav/nothing/here',
)
# everything the server answers besides the DAV tree and the JSON API; a new route must be added here on purpose
OTHER_ROUTES = {'/healthz', '/assets', '/{path:path}', '/.well-known/caldav', '/.well-known/carddav', '/dav', '/dav/{path:path}'}


@pytest.mark.parametrize('method', METHODS)
async def test_every_dav_request_needs_an_account(method: str, alice: Dav, client: httpx2.AsyncClient) -> None:
  assert (await alice.put(f'{CALENDAR}a.ics', event('a', summary='Secret'))).status == 201

  answers = [await client.request(method, url, headers={'Depth': '0'}) for url in URLS]

  assert {answer.status_code for answer in answers} == {401}
  # the same answer for what exists and what does not: names cannot be guessed
  assert len({answer.text for answer in answers}) == 1
  assert all(answer.headers['www-authenticate'].startswith('Basic ') for answer in answers)


async def test_sharing_with_everybody_means_everybody_with_an_account(alice: Dav, client: httpx2.AsyncClient, db: AsyncSession) -> None:
  await alice.put(f'{CALENDAR}a.ics', event('a', summary='Shared'))
  ace = '<D:ace><D:principal><D:{}/></D:principal><D:grant><D:privilege><D:read/></D:privilege></D:grant></D:ace>'
  assert (await alice.request('ACL', CALENDAR, f'<D:acl>{ace.format("authenticated")}</D:acl>')).status == 200
  carol = Dav(client, await make_key(db, await make_user(db, 'carol@example.org')))

  assert 'Shared' in (await carol.get(f'{CALENDAR}a.ics')).text
  assert (await client.get(f'{CALENDAR}a.ics')).status_code == 401

  for nobody in ('all', 'unauthenticated'):
    refused = await alice.request('ACL', CALENDAR, f'<D:acl>{ace.format(nobody)}</D:acl>')
    assert (refused.status, 'allowed-principal' in refused.text) == (403, True)
  owner = await principals.by_name(db, 'alice')
  assert owner is not None
  scope = await collections.default_calendar(db, owner)
  assert scope is not None
  assert {row.grantee_kind for row in await collections.grants_on(db, scope)} == {GranteeKind.AUTHENTICATED}


@pytest.mark.parametrize('path', ['/public/links/x.ics', '/public/freebusy/alice.ifb', f'{CALENDAR}?ticket=x'])
async def test_there_are_no_public_urls(path: str, client: httpx2.AsyncClient) -> None:
  assert (await client.get(path)).status_code in {401, 404}


async def test_busy_times_cannot_be_published_by_default(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession) -> None:
  act_as(app, await make_user(db, 'ann@example.org'))
  calendar_id = (await client.get('/api/v1/collections', params={'kind': 'calendar'})).json()[0]['id']

  for method in ('GET', 'PUT', 'DELETE'):
    assert (await client.request(method, f'/api/v1/collections/{calendar_id}/free-busy-link')).status_code == 404
  assert (await client.get('/api/v1/instance')).json()['public_free_busy'] is False
  assert (await client.get('/freebusy/x.ifb')).status_code == 404


async def test_a_ticket_header_is_no_login(alice: Dav, client: httpx2.AsyncClient) -> None:
  assert (await alice.request('MKTICKET', CALENDAR)).status == 405
  assert (await client.get(CALENDAR, headers={'Ticket': 'x'})).status_code == 401


def test_no_other_routes(app: fastapi.FastAPI) -> None:
  paths = {str(getattr(route, 'path', '')) for route in app.routes if getattr(route, 'path', None)}

  assert {path for path in paths if not path.startswith('/api/')} <= OTHER_ROUTES
