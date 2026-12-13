"""WebDAV: discovery, storing and changing objects, properties, locks, moving, bindings (RFC 4918, 5397, 5689, 5842, 5995)."""

import base64

import fastapi
import httpx2
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from backend.settings import Settings
from tests.conftest import STRONG_PASSWORD, make_key, make_user
from tests.dav import Dav, card, event

pytestmark = pytest.mark.anyio

CALENDAR = '/dav/calendars/alice/default/'
CONTACTS = '/dav/addressbooks/alice/default/'


# --- authentication and discovery ---------------------------------------------------------------------------------------


async def test_discovery_from_the_well_known_url_to_the_calendar(client: httpx2.AsyncClient, alice: Dav) -> None:
  redirect = await client.request('PROPFIND', '/.well-known/caldav')
  assert (redirect.status_code, redirect.headers['location']) == (301, '/dav/')
  assert (await client.get('/.well-known/carddav')).headers['location'] == '/dav/'

  root = await alice.propfind('/dav/', 'D:current-user-principal', 'D:resourcetype')
  principal = root.texts('//D:current-user-principal/D:href')[0]
  assert principal == '/dav/principals/alice/'

  homes = await alice.propfind(principal, 'C:calendar-home-set', 'A:addressbook-home-set', 'C:calendar-user-address-set', 'C:schedule-inbox-URL')
  assert homes.texts('//C:calendar-home-set/D:href') == ['/dav/calendars/alice/']
  assert homes.texts('//A:addressbook-home-set/D:href') == ['/dav/addressbooks/alice/']
  assert 'mailto:alice@example.org' in homes.texts('//C:calendar-user-address-set/D:href')
  assert homes.texts('//C:schedule-inbox-URL/D:href') == ['/dav/calendars/alice/inbox/']

  calendars = await alice.propfind('/dav/calendars/alice/', 'D:resourcetype', 'D:displayname', depth='1')
  assert set(calendars.hrefs) == {'/dav/calendars/alice/', CALENDAR, '/dav/calendars/alice/inbox/', '/dav/calendars/alice/outbox/'}
  assert len(calendars.find('//D:resourcetype/C:calendar')) == 1
  books = await alice.propfind('/dav/addressbooks/alice/', 'D:resourcetype', depth='1')
  assert books.hrefs == ['/dav/addressbooks/alice/', CONTACTS]


async def test_options_announces_the_standards(alice: Dav) -> None:
  answer = await alice.request('OPTIONS', CALENDAR)

  assert answer.status == 200
  classes = {item.strip() for item in answer.headers['dav'].split(',')}
  assert classes >= {'1', '2', '3', 'access-control', 'calendar-access', 'addressbook', 'extended-mkcol', 'calendar-auto-schedule', 'bind'}
  assert 'MKCALENDAR' in answer.headers['allow']
  assert 'PUT' not in answer.headers['allow']  # objects are stored inside the collection


async def test_requests_need_credentials(client: httpx2.AsyncClient, anonymous: Dav, alice: Dav) -> None:
  refused = await anonymous.propfind(CALENDAR, 'D:displayname')
  assert refused.status == 401
  assert refused.headers['www-authenticate'] == 'Basic realm="horae", charset="UTF-8"'

  assert alice.token is not None
  basic = base64.b64encode(f'anything:{alice.token}'.encode()).decode()
  assert (await client.request('PROPFIND', CALENDAR, headers={'Authorization': f'Basic {basic}', 'Depth': '0'})).status_code == 207
  assert (await Dav(client, 'hor_wrong').propfind(CALENDAR)).status == 401


async def test_the_account_password_needs_the_setting(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession, settings: Settings) -> None:
  user = await make_user(db, 'carol@example.org')
  basic = {'Authorization': f'Basic {base64.b64encode(f"carol@example.org:{STRONG_PASSWORD}".encode()).decode()}', 'Depth': '0'}
  wrong = {'Authorization': f'Basic {base64.b64encode(b"carol@example.org:nope").decode()}', 'Depth': '0'}
  url = '/dav/calendars/carol/'
  assert (await client.request('PROPFIND', url, headers=basic)).status_code == 401

  app.state.settings = settings.model_copy(update={'dav': settings.dav.model_copy(update={'allow_account_password': True})})
  for _ in range(2):  # the second time from the cache of verified passwords
    assert (await client.request('PROPFIND', url, headers=basic)).status_code == 207
  assert (await client.request('PROPFIND', url, headers=wrong)).status_code == 401

  user.otp_required = True
  await db.commit()
  assert (await client.request('PROPFIND', url, headers=basic)).status_code == 401  # Basic has no second factor


async def test_a_browser_session_does_not_authenticate_dav(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  await make_user(db, 'carol@example.org')
  assert (await client.post('/api/v1/auth/login', json={'email': 'carol@example.org', 'password': STRONG_PASSWORD})).status_code == 200

  assert (await client.request('PROPFIND', '/dav/calendars/carol/', headers={'Depth': '0'})).status_code == 401


async def test_a_read_only_key_cannot_write(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  user = await make_user(db, 'alice@example.org')
  reader = Dav(client, await make_key(db, user, read_only=True))

  assert (await reader.propfind(CALENDAR, 'D:displayname')).status == 207
  refused = await reader.put(f'{CALENDAR}a.ics', event('a'))
  assert (refused.status, refused.condition) == (403, 'need-privileges')


# --- objects ------------------------------------------------------------------------------------------------------------


async def test_objects_are_stored_exactly_as_sent(alice: Dav) -> None:
  data = event('a', x_custom='kept; as-is')

  created = await alice.put(f'{CALENDAR}a.ics', data)
  assert created.status == 201
  stored = await alice.get(f'{CALENDAR}a.ics')
  assert stored.text == data
  assert stored.headers['etag'] == created.headers['etag']
  assert stored.headers['content-type'].startswith('text/calendar')
  assert (await alice.request('HEAD', f'{CALENDAR}a.ics')).headers['etag'] == created.headers['etag']

  assert (await alice.put(f'{CALENDAR}a.ics', event('a', summary='New'))).status == 204
  assert (await alice.request('DELETE', f'{CALENDAR}a.ics')).status == 204
  assert (await alice.get(f'{CALENDAR}a.ics')).status == 404


async def test_conditional_requests(alice: Dav) -> None:
  url = f'{CALENDAR}a.ics'
  tag = (await alice.put(url, event('a'), If_None_Match='*')).headers['etag']

  assert (await alice.put(url, event('a'), If_None_Match='*')).status == 412
  assert (await alice.put(url, event('a'), If_Match='"other"')).status == 412
  assert (await alice.get(url, If_None_Match=tag)).status == 304
  assert (await alice.put(url, event('a', summary='New'), If_Match=tag)).status == 204
  assert (await alice.request('DELETE', url, If_Match=tag)).status == 412
  assert (await alice.put(f'{CALENDAR}b.ics', event('b'), If_Match='*')).status == 412


async def test_an_if_header_cannot_probe_a_calendar_one_may_not_read(alice: Dav, bob: Dav) -> None:
  url = f'{CALENDAR}a.ics'
  etag = (await alice.put(url, event('a'))).headers['etag']

  # the condition itself holds for alice, so the etag is right
  assert (await alice.put(f'{CALENDAR}b.ics', event('b'), If=f'<{url}> ([{etag}])')).status == 201

  # bob names the same tag: without the privilege the conditions of that list do not hold, and the etag of
  # another person's object never becomes an oracle across accounts
  refused = await bob.put('/dav/calendars/bob/default/b.ics', event('c'), If=f'<{url}> ([{etag}])')
  assert refused.status == 412
  assert (await bob.get('/dav/calendars/bob/default/b.ics')).status == 404


async def test_prefer_return_representation(alice: Dav) -> None:
  answer = await alice.put(f'{CALENDAR}a.ics', event('a'), Prefer='return=representation')

  assert (answer.status, answer.text) == (201, event('a'))
  assert answer.headers['preference-applied'] == 'return=representation'


async def test_post_adds_a_member_with_a_name_of_the_server(alice: Dav) -> None:
  target = (await alice.propfind(CALENDAR, 'D:add-member')).texts('//D:add-member/D:href')[0]

  created = await alice.request('POST', target, event('a'), Content_Type='text/calendar')

  assert created.status == 201
  assert (await alice.get(created.headers['location'])).text == event('a')


@pytest.mark.parametrize(
  ('method', 'url', 'status'),
  [
    ('GET', '/dav/calendars/nobody/default/a.ics', 404),
    ('PUT', '/dav/calendars/alice/missing/a.ics', 409),
    ('PUT', '/dav/calendars/alice/default/', 405),
    ('DELETE', '/dav/principals/alice/', 405),
    ('GET', '/dav/calendars/alice/default/%ff.ics', 400),
    ('PATCH', '/dav/calendars/alice/default/a.ics', 405),
    ('DELETE', '/dav/calendars/alice/inbox/', 403),
  ],
)
async def test_impossible_requests(alice: Dav, method: str, url: str, status: int) -> None:
  assert (await alice.request(method, url, event('a') if method == 'PUT' else b'')).status == status


async def test_names_are_percent_encoded_once(alice: Dav) -> None:
  url = f'{CALENDAR}a%20b%2520%C3%A9.ics'
  assert (await alice.put(url, event('a'))).status == 201

  listing = await alice.propfind(CALENDAR, 'D:getetag', depth='1')

  assert listing.hrefs[1:] == [url]
  assert (await alice.get(url)).status == 200


# --- properties ---------------------------------------------------------------------------------------------------------


async def test_propfind_reports_missing_properties_and_honours_prefer_minimal(alice: Dav) -> None:
  full = await alice.propfind(CALENDAR, 'D:displayname', 'D:nothing')
  assert full.texts('//D:propstat/D:status') == ['HTTP/1.1 200 OK', 'HTTP/1.1 404 Not Found']

  minimal = await alice.propfind(CALENDAR, 'D:displayname', 'D:nothing', Prefer='return=minimal')
  assert minimal.texts('//D:propstat/D:status') == ['HTTP/1.1 200 OK']


async def test_propfind_without_depth_is_refused_as_infinite(alice: Dav) -> None:
  answer = await alice.request('PROPFIND', CALENDAR)

  assert (answer.status, answer.condition) == (403, 'propfind-finite-depth')


async def test_allprop_and_propname(alice: Dav) -> None:
  everything = await alice.request('PROPFIND', CALENDAR, '<D:propfind><D:allprop/></D:propfind>', Depth='0')
  assert everything.texts('//D:displayname') == ['Calendar']
  assert not everything.find('//C:max-resource-size')  # RFC 4791 §5.2: not in allprop

  names = await alice.request('PROPFIND', CALENDAR, '<D:propfind><D:propname/></D:propfind>', Depth='0')
  assert names.find('//C:max-resource-size')
  assert names.texts('//D:displayname') == ['']


async def test_proppatch_is_all_or_nothing(alice: Dav) -> None:
  changed = await alice.proppatch(CALENDAR, set_='<D:displayname>Work</D:displayname><I:calendar-color>#FF0000FF</I:calendar-color><D:mine><D:x/></D:mine>')
  assert changed.texts('//D:status') == ['HTTP/1.1 200 OK']

  refused = await alice.proppatch(CALENDAR, set_='<D:displayname>Other</D:displayname><D:getetag>x</D:getetag>')
  assert sorted(refused.texts('//D:propstat/D:status')) == ['HTTP/1.1 403 Forbidden', 'HTTP/1.1 424 Failed Dependency']

  stored = await alice.propfind(CALENDAR, 'D:displayname', 'I:calendar-color', 'D:mine')
  assert (stored.texts('//D:displayname'), stored.texts('//I:calendar-color')) == (['Work'], ['#FF0000FF'])
  assert stored.find('//D:mine/D:x')
  await alice.proppatch(CALENDAR, remove='<D:mine/>')
  assert 'HTTP/1.1 404 Not Found' in (await alice.propfind(CALENDAR, 'D:mine')).texts('//D:status')


@pytest.mark.parametrize('body', [b'<not xml', b'<!DOCTYPE x [<!ENTITY a "b">]><D:propfind xmlns:D="DAV:"><D:prop>&a;</D:prop></D:propfind>'])
async def test_malformed_and_dangerous_xml_is_refused(alice: Dav, body: bytes) -> None:
  assert (await alice.request('PROPFIND', CALENDAR, body, Depth='0')).status == 400


# --- collections --------------------------------------------------------------------------------------------------------


async def test_extended_mkcol_creates_an_address_book(alice: Dav) -> None:
  body = (
    '<D:mkcol><D:set><D:prop><D:resourcetype><D:collection/><A:addressbook/></D:resourcetype>'
    '<D:displayname>Team</D:displayname><A:addressbook-description>Us</A:addressbook-description></D:prop></D:set></D:mkcol>'
  )
  assert (await alice.request('MKCOL', '/dav/addressbooks/alice/team/', body)).status == 201

  stored = await alice.propfind('/dav/addressbooks/alice/team/', 'D:displayname', 'A:addressbook-description')
  assert (stored.texts('//D:displayname'), stored.texts('//A:addressbook-description')) == (['Team'], ['Us'])
  assert (await alice.request('MKCOL', '/dav/addressbooks/alice/team/', body)).status == 405
  assert (await alice.request('DELETE', '/dav/addressbooks/alice/team/')).status == 204


async def test_plain_collections_and_failing_properties_create_nothing(alice: Dav) -> None:
  plain = await alice.request('MKCOL', '/dav/calendars/alice/plain/')
  assert (plain.status, plain.condition) == (403, 'valid-resourcetype')

  body = '<C:mkcalendar><D:set><D:prop><D:displayname>X</D:displayname><D:getetag>1</D:getetag></D:prop></D:set></C:mkcalendar>'
  failed = await alice.request('MKCALENDAR', '/dav/calendars/alice/x/', body)
  assert failed.status == 403
  assert failed.find('/C:mkcalendar-response/D:propstat')
  assert (await alice.propfind('/dav/calendars/alice/x/')).status == 404


async def test_renaming_a_collection(alice: Dav) -> None:
  await alice.request('MKCALENDAR', '/dav/calendars/alice/old/')
  await alice.put('/dav/calendars/alice/old/a.ics', event('a'))

  moved = await alice.request('MOVE', '/dav/calendars/alice/old/', Destination='https://testserver/dav/calendars/alice/new/')

  assert moved.status == 201
  assert (await alice.get('/dav/calendars/alice/new/a.ics')).status == 200
  assert (await alice.request('MOVE', '/dav/calendars/alice/new/', Destination=CALENDAR)).status == 403
  assert (await alice.request('MOVE', '/dav/calendars/alice/new/', Destination='https://elsewhere.example/dav/x/')).status == 502


# --- COPY, MOVE ---------------------------------------------------------------------------------------------------------


async def test_moving_and_copying_objects(alice: Dav) -> None:
  await alice.request('MKCALENDAR', '/dav/calendars/alice/second/')
  await alice.put(f'{CALENDAR}a.ics', event('a'))
  await alice.proppatch(f'{CALENDAR}a.ics', set_='<D:mine>1</D:mine>')
  second = '/dav/calendars/alice/second/a.ics'

  assert (await alice.request('COPY', f'{CALENDAR}a.ics', Destination=second)).status == 201
  assert (await alice.propfind(second, 'D:mine')).texts('//D:mine') == ['1']
  conflict = await alice.request('COPY', f'{CALENDAR}a.ics', Destination=f'{CALENDAR}b.ics')
  assert (conflict.status, conflict.condition) == (409, 'no-uid-conflict')

  assert (await alice.request('MOVE', f'{CALENDAR}a.ics', Destination=second, Overwrite='F')).status == 412
  assert (await alice.request('MOVE', f'{CALENDAR}a.ics', Destination=second)).status == 204
  assert (await alice.get(f'{CALENDAR}a.ics')).status == 404
  assert (await alice.request('MOVE', second, Destination='/dav/calendars/alice/second/renamed.ics')).status == 201
  assert (await alice.request('MOVE', '/dav/calendars/alice/second/renamed.ics', Destination=f'{CONTACTS}a.ics')).status == 403


# --- locks --------------------------------------------------------------------------------------------------------------

LOCK = '<D:lockinfo><D:lockscope><D:exclusive/></D:lockscope><D:locktype><D:write/></D:locktype><D:owner>me</D:owner></D:lockinfo>'


async def test_a_lock_protects_until_its_token_is_shown(alice: Dav) -> None:
  url = f'{CALENDAR}a.ics'
  await alice.put(url, event('a'))
  locked = await alice.request('LOCK', url, LOCK, Timeout='Second-600')
  token = locked.headers['lock-token']
  assert locked.status == 200
  assert locked.texts('//D:locktoken/D:href') == [token.strip('<>')]

  refused = await alice.put(url, event('a', summary='New'))
  assert (refused.status, refused.condition) == (423, 'lock-token-submitted')
  assert (await alice.request('LOCK', url, LOCK)).status == 423
  assert (await alice.request('DELETE', url)).status == 423
  assert (await alice.put(url, event('a', summary='New'), If=f'({token})')).status == 204
  assert (await alice.request('LOCK', url, If=f'({token})', Timeout='Second-60')).status == 200  # refresh

  assert (await alice.request('UNLOCK', url, Lock_Token='<urn:uuid:other>')).status == 409  # noqa: S106  # a made-up lock token
  assert (await alice.request('UNLOCK', url, Lock_Token=token)).status == 204
  assert (await alice.request('DELETE', url)).status == 204


async def test_a_lock_of_infinite_depth_covers_the_members(alice: Dav) -> None:
  await alice.put(f'{CALENDAR}a.ics', event('a'))
  token = (await alice.request('LOCK', CALENDAR, LOCK)).headers['lock-token']

  assert (await alice.put(f'{CALENDAR}a.ics', event('a', summary='New'))).status == 423
  assert (await alice.put(f'{CALENDAR}b.ics', event('b'))).status == 423
  assert (await alice.put(f'{CALENDAR}b.ics', event('b'), If=f'<{CALENDAR}> ({token})')).status == 201


# --- synchronisation ----------------------------------------------------------------------------------------------------


async def test_sync_collection_reports_changes_once(alice: Dav) -> None:
  await alice.put(f'{CALENDAR}a.ics', event('a'))
  await alice.put(f'{CALENDAR}b.ics', event('b'))
  changes, token = await alice.sync(CALENDAR)
  assert changes == {'a.ics': '200', 'b.ics': '200'}
  assert (await alice.sync(CALENDAR, token))[0] == {}

  await alice.put(f'{CALENDAR}b.ics', event('b', summary='New'))
  await alice.put(f'{CALENDAR}c.ics', event('c'))
  await alice.put(f'{CALENDAR}d.ics', event('d'))
  await alice.request('DELETE', f'{CALENDAR}a.ics')
  await alice.request('DELETE', f'{CALENDAR}d.ics')  # created and deleted since the token: still reported (RFC 6578 §3.5.2)
  changes, token = await alice.sync(CALENDAR, token)
  assert changes == {'a.ics': '404', 'b.ics': '200', 'c.ics': '200', 'd.ics': '404'}

  await alice.request('MOVE', f'{CALENDAR}c.ics', Destination=f'{CALENDAR}e.ics')
  assert (await alice.sync(CALENDAR, token))[0] == {'c.ics': '404', 'e.ics': '200'}


async def test_sync_collection_in_pages(alice: Dav) -> None:
  for name in 'abc':
    await alice.put(f'{CALENDAR}{name}.ics', event(name))
  body = (
    '<D:sync-collection><D:sync-token>{}</D:sync-token><D:sync-level>1</D:sync-level><D:limit><D:nresults>2</D:nresults></D:limit><D:prop/></D:sync-collection>'
  )

  first = await alice.report(CALENDAR, body.format(''), depth='0')
  assert first.hrefs == [f'{CALENDAR}a.ics', f'{CALENDAR}b.ics', CALENDAR]
  assert first.texts(f'//D:response[D:href="{CALENDAR}"]/D:status') == ['HTTP/1.1 507 Insufficient Storage']
  rest = await alice.report(CALENDAR, body.format(first.texts('/D:multistatus/D:sync-token')[0]), depth='0')
  assert rest.hrefs == [f'{CALENDAR}c.ics']


async def test_an_unknown_sync_token_is_refused(alice: Dav) -> None:
  body = '<D:sync-collection><D:sync-token>data:,other/1</D:sync-token><D:sync-level>1</D:sync-level><D:prop/></D:sync-collection>'
  answer = await alice.report(CALENDAR, body, depth='0')

  assert (answer.status, answer.condition) == (403, 'valid-sync-token')


# --- bindings -----------------------------------------------------------------------------------------------------------


async def test_a_shared_calendar_is_bound_into_the_own_home(alice: Dav, bob: Dav) -> None:
  await alice.put(f'{CALENDAR}a.ics', event('a'))
  bind = f'<D:bind><D:segment>from-alice</D:segment><D:href>{CALENDAR}</D:href></D:bind>'
  assert (await bob.request('BIND', '/dav/calendars/bob/', bind)).status == 403

  acl = '<D:acl><D:ace><D:principal><D:href>/dav/principals/bob/</D:href></D:principal><D:grant><D:privilege><D:read/></D:privilege></D:grant></D:ace></D:acl>'
  assert (await alice.request('ACL', CALENDAR, acl)).status == 200
  assert (await bob.request('BIND', '/dav/calendars/bob/', bind)).status == 201

  bound = '/dav/calendars/bob/from-alice/'
  assert bound in (await bob.propfind('/dav/calendars/bob/', 'D:resourcetype', depth='1')).hrefs
  assert (await bob.get(f'{bound}a.ics')).status == 200
  same = [(await bob.propfind(url, 'D:resource-id')).texts('//D:resource-id/D:href') for url in (bound, CALENDAR)]
  assert same[0] == same[1]

  # name and colour of the binding are Bob's own
  assert (await bob.proppatch(bound, set_='<D:displayname>Alice</D:displayname>')).texts('//D:status') == ['HTTP/1.1 200 OK']
  assert (await alice.propfind(CALENDAR, 'D:displayname')).texts('//D:displayname') == ['Calendar']

  assert (await bob.request('UNBIND', '/dav/calendars/bob/', '<D:unbind><D:segment>from-alice</D:segment></D:unbind>')).status == 200
  assert (await alice.get(f'{CALENDAR}a.ics')).status == 200


async def test_contacts_and_calendars_do_not_mix(alice: Dav) -> None:
  wrong = await alice.put(f'{CONTACTS}a.vcf', event('a'))
  assert (wrong.status, wrong.condition) == (403, 'supported-address-data')
  wrong = await alice.put(f'{CALENDAR}a.ics', card('a', 'Ann'))
  assert (wrong.status, wrong.condition) == (403, 'supported-calendar-data')


async def test_a_member_created_and_removed_between_two_reports_is_reported(alice: Dav) -> None:
  _, token = await alice.sync(CALENDAR)
  await alice.put(f'{CALENDAR}short.ics', event('short'))
  await alice.request('DELETE', f'{CALENDAR}short.ics')

  changes, token = await alice.sync(CALENDAR, token)
  assert changes == {'short.ics': '404'}  # RFC 6578 §3.5.2

  await alice.put(f'{CALENDAR}short.ics', event('short'))
  assert (await alice.sync(CALENDAR, token))[0] == {'short.ics': '200'}
