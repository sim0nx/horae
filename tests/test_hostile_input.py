"""Input made to break the server or the calendars of other people."""

import datetime as dt
import logging
import zoneinfo
from typing import Any

import fastapi
import httpx2
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.proxy import ProxyHeadersMiddleware
from backend.auth import throttle
from backend.auth.permissions import BuiltinRole
from backend.dav import xml
from backend.dav.errors import DavError
from backend.db.models import CollectionKind
from backend.ical import calendar as ical
from backend.ical import itip
from backend.services import groups, transfer, users
from tests.conftest import act_as, make_user
from tests.dav import Dav, calendar, card, event

pytestmark = pytest.mark.anyio

CALENDAR = '/dav/calendars/alice/default/'
CONTACTS = '/dav/addressbooks/alice/default/'
BOB = '/dav/calendars/bob/default/'
EVERYTHING = '<C:calendar-query><D:prop><C:calendar-data/></D:prop><C:filter><C:comp-filter name="VCALENDAR"/></C:filter></C:calendar-query>'


@pytest.mark.parametrize('char', ['￾', '￿'])
async def test_characters_xml_cannot_hold_are_not_stored(char: str, alice: Dav) -> None:
  refused = await alice.put(f'{CALENDAR}a.ics', event('a', summary=f'x{char}'))
  assert (refused.status, refused.condition) == (403, 'valid-calendar-data')
  refused = await alice.put(f'{CONTACTS}a.vcf', card('a', f'x{char}'))
  assert (refused.status, refused.condition) == (403, 'valid-address-data')


def test_an_answer_survives_a_bad_character_that_is_stored_already() -> None:
  assert xml.element(xml.dav('displayname'), text='a\x01b￿').text == 'a�b�'


async def test_names_cannot_break_the_home_of_somebody_else(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession) -> None:
  act_as(app, await make_user(db, 'ann@example.org', BuiltinRole.USER))
  for bad in ('a\x01', 'a\x00', 'a￿'):
    answer = await client.post('/api/v1/collections', json={'kind': 'calendar', 'display_name': bad})
    assert answer.status_code == 422
  # not in a body: the database refuses it
  assert (await client.get('/api/v1/principals', params={'q': 'a\x00'})).status_code in {200, 422}


async def test_an_answer_cannot_add_instances_to_a_meeting(alice: Dav, bob: Dav) -> None:
  people = (
    'ORGANIZER:mailto:alice@example.org',
    'ATTENDEE;PARTSTAT=ACCEPTED:mailto:alice@example.org',
    'ATTENDEE;PARTSTAT=NEEDS-ACTION:mailto:bob@example.org',
  )
  data = event('m', rrule='FREQ=WEEKLY').replace('END:VEVENT', '\r\n'.join([*people, 'END:VEVENT']))
  assert (await alice.put(f'{CALENDAR}m.ics', data)).status == 201
  link = next(item for item in (await bob.propfind(BOB, 'D:getetag', depth='1')).hrefs if item.endswith('.ics'))
  received = (await bob.get(link)).text.replace('\r\n ', '')

  def answer(date: str) -> str:
    start, end = received.index('BEGIN:VEVENT'), received.index('END:VEVENT') + len('END:VEVENT\r\n')
    override = received[start:end].replace('PARTSTAT=NEEDS-ACTION', 'PARTSTAT=ACCEPTED').replace('RRULE:FREQ=WEEKLY\r\n', f'RECURRENCE-ID:{date}T090000Z\r\n')
    return received[:end] + override.replace('20260302T', f'{date}T') + received[end:]

  assert (await bob.put(link, answer('20260303'))).status == 204  # a Tuesday; the meeting is on Mondays
  assert '20260303' not in (await alice.get(f'{CALENDAR}m.ics')).text
  assert (await bob.put(link, answer('20260309'))).status == 204
  assert 'RECURRENCE-ID:20260309T090000Z' in (await alice.get(f'{CALENDAR}m.ics')).text


async def test_expanding_groups_is_limited(alice: Dav, db: AsyncSession) -> None:
  group = await groups.create_group(db, name='team', description='')
  member = await users.find_user_by_email(db, 'alice@example.org')
  assert member is not None
  await groups.add_member(db, group, user_id=member.id)
  for number in range(12):
    await groups.add_member(db, group, user_id=(await make_user(db, f'p{number}@example.org')).id)
  await db.commit()

  def nested(levels: int) -> str:
    inner = nested(levels - 1) if levels else ''
    name = 'group-member-set' if levels % 2 else 'group-membership'
    return f'<D:property name="{name}">{inner}</D:property>'

  url = '/dav/principals/team/'
  assert (await alice.report(url, f'<D:expand-property>{nested(1)}</D:expand-property>', depth='0')).status == 207
  refused = await alice.report(url, f'<D:expand-property>{nested(5)}</D:expand-property>', depth='0')
  assert (refused.status, refused.condition) == (403, 'number-of-matches-within-limits')
  assert (await alice.report(url, '<D:expand-property><D:property name="a b"/></D:expand-property>', depth='0')).status == 400


async def test_one_object_is_answered_once(alice: Dav) -> None:
  await alice.put(f'{CALENDAR}a.ics', event('a'))
  body = f'<C:calendar-multiget><D:prop><C:calendar-data/></D:prop>{f"<D:href>{CALENDAR}a.ics</D:href>" * 1000}</C:calendar-multiget>'
  assert (await alice.report(CALENDAR, body)).text.count('BEGIN:VEVENT') == 1


async def test_the_size_of_an_answer_is_limited(alice: Dav, monkeypatch: pytest.MonkeyPatch) -> None:
  for name in 'abc':
    await alice.put(f'{CALENDAR}{name}.ics', event(name, description='x' * 1000))
  monkeypatch.setattr('backend.dav.reports.MAX_ANSWER_BYTES', 1500)
  assert (await alice.report(CALENDAR, EVERYTHING)).text.count('BEGIN:VEVENT') == 2
  links = ''.join(f'<D:href>{CALENDAR}{name}.ics</D:href>' for name in 'abc')
  found = await alice.report(CALENDAR, f'<C:calendar-multiget><D:prop><C:calendar-data/></D:prop>{links}</C:calendar-multiget>')
  assert (found.text.count('BEGIN:VEVENT'), found.text.count('HTTP/1.1 507')) == (2, 1)


async def test_headers_and_numbers(alice: Dav) -> None:
  await alice.put(f'{CALENDAR}a.ics', event('a'))
  assert (await alice.put(f'{CALENDAR}a.ics', event('a'), If='<' * 5000)).status == 400
  many = ''.join(f'<X:p{number} xmlns:X="urn:x"/>' for number in range(501))
  assert (await alice.request('PROPFIND', CALENDAR, f'<D:propfind><D:prop>{many}</D:prop></D:propfind>', Depth='0')).status == 400
  order = '<I:calendar-order xmlns:I="http://apple.com/ns/ical/">{}</I:calendar-order>'
  for text in ('²', '--5', '9' * 9):
    assert 'HTTP/1.1 409' in (await alice.proppatch(CALENDAR, set_=order.format(text))).text
  assert (await alice.request('COPY', f'{CALENDAR}a.ics', Destination='http://[')).status == 400


async def test_locks_are_limited(alice: Dav) -> None:
  def info(owner: str) -> str:
    return f'<D:lockinfo><D:lockscope><D:shared/></D:lockscope><D:locktype><D:write/></D:locktype><D:owner>{owner}</D:owner></D:lockinfo>'

  assert (await alice.request('LOCK', CALENDAR, info('x' * 5000))).status == 507
  assert {(await alice.request('LOCK', CALENDAR, info('me'))).status for _ in range(50)} == {200}
  assert (await alice.request('LOCK', CALENDAR, info('me'))).status == 507


def test_naming_every_timezone_is_cheap_the_second_time() -> None:
  names = sorted(zoneinfo.available_timezones())[:50]
  data = event('a', **{f'x_{number};tzid={name}': '1' for number, name in enumerate(names)})
  assert ical.with_timezones(data) == ical.with_timezones(data)


def test_an_import_cannot_multiply_itself(monkeypatch: pytest.MonkeyPatch) -> None:
  monkeypatch.setattr(transfer, 'MAX_EXPANDED_BYTES', 100_000)
  zone = ('BEGIN:VTIMEZONE', 'TZID:Z', 'X-PAD:' + 'x' * 5000, 'END:VTIMEZONE')
  events = [line for n in range(50) for line in ('BEGIN:VEVENT', f'UID:{n}', 'DTSTART;TZID=Z:20260101T000000', 'END:VEVENT')]
  with pytest.raises(DavError, match='too large'):
    transfer.split(CollectionKind.CALENDAR, calendar(*zone, *events))


def test_a_large_invitation_is_not_delivered() -> None:
  assert ical.is_costly(ical.parse_tree(event('a', description='x' * 200_000)))
  assert not ical.is_costly(ical.parse_tree(event('a', description='x' * 20_000)))


@pytest.mark.parametrize(
  ('key', 'expected'), [('20260302T090000Z', True), ('20260303T090000Z', False), ('20260309T090000Z', True), ('nonsense', False), ('99991231T090000Z', False)]
)
def test_takes_place(key: str, *, expected: bool) -> None:
  assert itip.takes_place(ical.parse_tree(event('a', rrule='FREQ=WEEKLY')), key) is expected


def test_an_ipv6_network_counts_as_one_address() -> None:
  assert throttle.ip_key('2001:db8:1:2::1') == throttle.ip_key('2001:db8:1:2:ffff::9') != throttle.ip_key('2001:db8:1:3::1')
  assert throttle.ip_key('::ffff:192.0.2.1') == throttle.ip_key('192.0.2.1') == 'ip:192.0.2.1'
  assert throttle.ip_key(None) == 'ip:unknown'


async def test_an_unknown_proxy_is_reported_once(caplog: pytest.LogCaptureFixture) -> None:
  seen: list[Any] = []

  async def inner(scope: Any, _receive: Any, _send: Any) -> None:
    seen.append(scope['client'][0])

  proxy = ProxyHeadersMiddleware(inner, trusted_proxies=('127.0.0.1',), trust_unix_socket=True)
  with caplog.at_level(logging.WARNING):
    for _ in range(3):
      await proxy({'type': 'http', 'client': ('172.17.0.1', 1), 'headers': [(b'x-forwarded-for', b'192.0.2.7')]}, None, None)  # ty: ignore[invalid-argument-type]  # not used
  assert seen == ['172.17.0.1'] * 3
  assert len([record for record in caplog.records if 'trusted_proxies' in record.message]) == 1


async def test_an_import_does_not_replace_private_entries(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession) -> None:
  ann, ben = await make_user(db, 'ann@example.org', BuiltinRole.USER), await make_user(db, 'ben@example.org', BuiltinRole.USER)
  act_as(app, ann)
  row = next(item for item in (await client.get('/api/v1/collections')).json() if item['kind'] == 'calendar')
  url = f'/api/v1/collections/{row["id"]}'
  assert (await client.post(f'{url}/import', content=event('secret', **{'class': 'PRIVATE'}))).json()['created'] == 1
  other = (await client.get('/api/v1/principals', params={'q': 'ben'})).json()[0]['id']
  assert (await client.put(f'{url}/grants', json={'grantee_id': other, 'level': 'write'})).status_code == 200

  act_as(app, ben)
  result = (
    await client.post(f'{url}/import', content=event('secret', start=dt.datetime(2027, 1, 1, tzinfo=dt.UTC).strftime('%Y%m%dT%H%M%SZ'), end='20270102T000000Z'))
  ).json()
  assert (result['updated'], result['failed']) == (0, 1)
