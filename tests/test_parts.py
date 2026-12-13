"""Collections are loaded bit by bit; locks and private properties in the web interface and the DAV tree."""

import datetime as dt
from typing import Any

import fastapi
import httpx2
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.permissions import BuiltinRole
from backend.dav import properties
from backend.db.models import Collection, Item
from backend.services import items, users
from tests.conftest import act_as, make_user
from tests.dav import Dav, calendar, card, event

pytestmark = pytest.mark.anyio

CALENDAR = '/dav/calendars/alice/default/'
CONTACTS = '/dav/addressbooks/alice/default/'
ALL = '<C:calendar-query><D:prop><D:getetag/></D:prop><C:filter><C:comp-filter name="VCALENDAR"/></C:filter></C:calendar-query>'
SYNC = '<D:sync-collection><D:sync-token>{}</D:sync-token><D:sync-level>1</D:sync-level><D:prop><D:getetag/></D:prop></D:sync-collection>'
LOCK = '<D:lockinfo><D:lockscope><D:exclusive/></D:lockscope><D:locktype><D:write/></D:locktype></D:lockinfo>'


@pytest.fixture
def small_parts(monkeypatch: pytest.MonkeyPatch) -> None:
  monkeypatch.setattr(items, 'PART_OBJECTS', 3)


@pytest.mark.usefixtures('small_parts')
async def test_nothing_is_lost_between_the_parts(alice: Dav, db: AsyncSession) -> None:
  names = [f'e{number:02}' for number in range(10)]
  for name in names:
    assert (await alice.put(f'{CALENDAR}{name}.ics', event(name))).status == 201
    assert (await alice.put(f'{CONTACTS}{name}.vcf', card(name, name.upper()))).status == 201
  expected = [f'{CALENDAR}{name}.ics' for name in names]

  assert (await alice.propfind(CALENDAR, 'D:getetag', depth='1')).hrefs == [CALENDAR, *expected]
  assert (await alice.report(CALENDAR, ALL)).hrefs == expected
  first = await alice.report(CALENDAR, SYNC.format(''), depth='0')
  assert sorted(first.hrefs) == expected
  found = await alice.report(
    CONTACTS, '<A:addressbook-query><D:prop><D:getetag/></D:prop><A:filter><A:prop-filter name="FN"/></A:filter></A:addressbook-query>'
  )
  assert len(found.hrefs) == 10
  assert [line for line in (await alice.get(CALENDAR)).text.splitlines() if line.startswith('UID:')] == [f'UID:{name}' for name in names]
  assert (await alice.get(CONTACTS)).text.count('END:VCARD') == 10

  book = (await db.scalars(sa.select(Collection).where(Collection.name == 'default').limit(1))).one()
  parts = [len(part) async for part in items.in_parts(db, Item.collection_id == book.id)]
  assert parts == [3, 3, 3, 1]


PROPFIND = '<D:propfind><D:prop><D:getetag/><D:displayname/></D:prop></D:propfind>'


@pytest.mark.usefixtures('small_parts')
async def test_a_collection_is_listed_while_the_answer_is_sent(alice: Dav) -> None:
  # PROPFIND Depth 1 sends its members part by part instead of building one tree of the whole collection
  names = [f'e{number:02}' for number in range(10)]
  for name in names:
    assert (await alice.put(f'{CALENDAR}{name}.ics', event(name))).status == 201

  answer = await alice.request('PROPFIND', CALENDAR, PROPFIND, Depth='1')
  assert answer.status == 207
  assert 'content-length' not in answer.headers  # sent as it is produced
  assert answer.hrefs == [CALENDAR, *[f'{CALENDAR}{name}.ics' for name in names]]
  assert answer.text.count('xmlns:D="DAV:"') == 1  # the namespaces are declared once, as in a document built whole
  assert len([tag for tag in answer.texts('/D:multistatus/D:response/D:propstat/D:prop/D:getetag') if tag]) == 10  # one per object

  minimal = await alice.request('PROPFIND', CALENDAR, PROPFIND, Depth='1', Prefer='return=minimal, depth-noroot')
  assert (minimal.headers['preference-applied'], minimal.hrefs[0]) == ('return=minimal', f'{CALENDAR}e00.ics')


@pytest.mark.usefixtures('small_parts')
async def test_a_failure_while_listing_ends_with_a_well_formed_answer(alice: Dav, monkeypatch: pytest.MonkeyPatch) -> None:
  for number in range(10):
    assert (await alice.put(f'{CALENDAR}e{number:02}.ics', event(f'e{number:02}'))).status == 201
  real = properties.read

  async def failing(ctx: Any, resource: Any, *args: Any, **kwargs: Any) -> Any:
    if resource.url.endswith('e05.ics'):
      raise RuntimeError('broken')
    return await real(ctx, resource, *args, **kwargs)

  monkeypatch.setattr(properties, 'read', failing)
  answer = await alice.request('PROPFIND', CALENDAR, PROPFIND, Depth='1')
  # the status line was sent before the failure: the document still ends properly and says it is incomplete
  assert answer.status == 207
  assert answer.hrefs[-1] == CALENDAR
  assert answer.texts('/D:multistatus/D:response/D:status')[-1] == 'HTTP/1.1 500 Internal Server Error'
  assert f'{CALENDAR}e05.ics' not in answer.hrefs


async def test_the_size_of_a_part_is_limited(alice: Dav, db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
  for name in 'abcd':
    await alice.put(f'{CALENDAR}{name}.ics', event(name, description='x' * 1000))
  monkeypatch.setattr(items, 'PART_BYTES', 2600)
  assert [len(part) async for part in items.in_parts(db, Item.component == 'VEVENT')] == [2, 2]
  monkeypatch.setattr(items, 'PART_BYTES', 1)  # an object larger than a part still comes
  assert [len(part) async for part in items.in_parts(db, Item.component == 'VEVENT')] == [1, 1, 1, 1]


@pytest.mark.usefixtures('small_parts')
async def test_an_exported_file_has_every_timezone_once_and_first(alice: Dav) -> None:
  zone = ('BEGIN:VTIMEZONE', 'TZID:Z', 'BEGIN:STANDARD', 'DTSTART:19700101T000000', 'TZOFFSETFROM:+0100', 'TZOFFSETTO:+0100', 'END:STANDARD', 'END:VTIMEZONE')
  for number in range(5):
    data = calendar(*zone, 'BEGIN:VEVENT', f'UID:{number}', 'DTSTAMP:20260101T000000Z', 'DTSTART;TZID=Z:20260101T000000', 'END:VEVENT')
    assert (await alice.put(f'{CALENDAR}{number}.ics', data)).status == 201

  answer = await alice.get(CALENDAR)
  blocks = [line for line in answer.text.splitlines() if line.startswith('BEGIN:V')]
  assert blocks == ['BEGIN:VCALENDAR', 'BEGIN:VTIMEZONE', *['BEGIN:VEVENT'] * 5]
  assert answer.text.endswith('END:VCALENDAR\r\n')

  tag = answer.headers['etag']
  assert (await alice.get(CALENDAR, If_None_Match=tag)).status == 304
  await alice.put(f'{CALENDAR}0.ics', event('0'))
  assert (await alice.get(CALENDAR, If_None_Match=tag)).status == 200
  head = await alice.request('HEAD', CALENDAR)
  assert (head.status, head.text) == (200, '')


async def test_properties_of_private_entries_stay_private(alice: Dav, bob: Dav) -> None:
  await alice.put(f'{CALENDAR}p.ics', event('p', **{'class': 'PRIVATE'}))
  note = '<X:note xmlns:X="urn:x">about the surgery</X:note>'
  assert 'HTTP/1.1 200' in (await alice.proppatch(f'{CALENDAR}p.ics', set_=note)).text
  ace = '<D:ace><D:principal><D:href>/dav/principals/bob/</D:href></D:principal><D:grant><D:privilege><D:read/></D:privilege><D:privilege><D:write/></D:privilege></D:grant></D:ace>'
  assert (await alice.request('ACL', CALENDAR, f'<D:acl>{ace}</D:acl>')).status == 200

  for body in ('<D:propfind><D:allprop/></D:propfind>', '<D:propfind><D:propname/></D:propfind>', f'<D:propfind><D:prop>{note}</D:prop></D:propfind>'):
    assert 'surgery' not in (await bob.request('PROPFIND', f'{CALENDAR}p.ics', body, Depth='0')).text
  assert 'HTTP/1.1 403' in (await bob.proppatch(f'{CALENDAR}p.ics', set_=note)).text
  assert 'surgery' in (await alice.request('PROPFIND', f'{CALENDAR}p.ics', '<D:propfind><D:allprop/></D:propfind>', Depth='0')).text


async def test_the_web_interface_respects_locks(app: fastapi.FastAPI, client: httpx2.AsyncClient, alice: Dav, db: AsyncSession) -> None:
  await alice.put(f'{CALENDAR}a.ics', event('a'))
  await alice.put(f'{CALENDAR}b.ics', event('b'))
  locked = await alice.request('LOCK', f'{CALENDAR}a.ics', LOCK)
  assert locked.status == 200
  user = await users.find_user_by_email(db, 'alice@example.org')
  act_as(app, user)
  own = next(row['id'] for row in (await client.get('/api/v1/collections')).json() if row['kind'] == 'calendar')
  ids = {name: str(await db.scalar(sa.select(Item.id).where(Item.uid == name))) for name in 'ab'}

  refused = await client.delete(f'/api/v1/events/{ids["a"]}')
  assert (refused.status_code, 'locked' in refused.json()['detail']) == (423, True)
  fields = {'summary': 'New', 'start': '2026-03-02T09:00', 'end': '2026-03-02T10:00', 'timezone': 'UTC'}
  assert (await client.put(f'/api/v1/events/{ids["a"]}', json=fields)).status_code == 423
  assert (await client.post(f'/api/v1/collections/{own}/import', content=event('c'))).status_code == 423
  assert (await client.put(f'/api/v1/events/{ids["b"]}', json=fields)).status_code == 200  # only one entry is locked

  assert (await alice.request('UNLOCK', f'{CALENDAR}a.ics', Lock_Token=locked.headers['lock-token'])).status == 204
  assert (await client.delete(f'/api/v1/events/{ids["a"]}')).status_code == 204

  whole = await alice.request('LOCK', CALENDAR, LOCK)
  assert whole.status == 200
  assert (await client.post('/api/v1/events', json=fields | {'collection_id': own})).status_code == 423


async def test_contacts_with_pictures_are_listed(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
  monkeypatch.setattr(items, 'PART_OBJECTS', 2)
  act_as(app, await make_user(db, 'ann@example.org', BuiltinRole.USER))
  book = next(row['id'] for row in (await client.get('/api/v1/collections')).json() if row['kind'] == 'addressbook')
  for name in ('Cleo', 'Anna', 'Dora', 'Bert', 'Emil'):
    assert (await client.post('/api/v1/contacts', json={'collection_id': book, 'full_name': name})).status_code == 201
  page = (await client.get('/api/v1/contacts', params={'limit': 4, 'offset': 1})).json()
  assert ([row['full_name'] for row in page['items']], page['total']) == (['Bert', 'Cleo', 'Dora', 'Emil'], 5)
  assert dt.datetime.fromisoformat(page['items'][0]['updated_at']).tzinfo is not None
