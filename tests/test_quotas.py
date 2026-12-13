"""Limits per owner, calculations in threads, and input that used to end in an internal error."""

import asyncio
import datetime as dt
import threading
import time
from typing import Any

import fastapi
import httpx2
import pyotp
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth import mfa
from backend.db.engine import Database
from backend.db.models import DavPrincipal, DeadProperty, Item, MessageCount, RecoveryCode
from backend.ical import calendar as ical
from backend.ical import contentlines
from backend.ical.contentlines import Component, Prop
from backend.services import compute, items, quotas
from backend.settings import Settings
from tests.conftest import make_user
from tests.dav import Dav, calendar, card, event

pytestmark = pytest.mark.anyio

CALENDAR = '/dav/calendars/alice/default/'
CONTACTS = '/dav/addressbooks/alice/default/'
BOB = '/dav/calendars/bob/default/'
INBOX = '/dav/calendars/bob/inbox/'


@pytest.fixture
def limit(app: fastapi.FastAPI, settings: Settings) -> Any:
  def apply(**limits: int) -> None:
    app.state.settings = settings.model_copy(update={'dav': settings.dav.model_copy(update=limits)})

  return apply


def meeting(uid: str, **props: str) -> str:
  people = ('ORGANIZER:mailto:alice@example.org', 'ATTENDEE;PARTSTAT=ACCEPTED:mailto:alice@example.org', 'ATTENDEE:mailto:bob@example.org')
  return event(uid, **props).replace('END:VEVENT', '\r\n'.join([*people, 'END:VEVENT']))


async def members(dav: Dav, url: str) -> int:
  return (await dav.propfind(url, 'D:getetag', depth='1')).text.count('.ics</')


# --- quotas -------------------------------------------------------------------------------------------------------------


async def test_the_number_of_objects_of_an_owner_is_limited(alice: Dav, limit: Any) -> None:
  limit(max_objects=2)
  assert (await alice.put(f'{CALENDAR}a.ics', event('a'))).status == 201
  assert (await alice.put(f'{CONTACTS}b.vcf', card('b', 'Bob'))).status == 201

  for url, data in ((f'{CALENDAR}c.ics', event('c')), (f'{CONTACTS}c.vcf', card('c', 'Cleo'))):
    refused = await alice.put(url, data)
    assert (refused.status, refused.condition) == (507, 'quota-not-exceeded')

  # what is there can still be changed and deleted, which makes room
  assert (await alice.put(f'{CALENDAR}a.ics', event('a', summary='Changed'))).status == 204
  assert (await alice.request('DELETE', f'{CONTACTS}b.vcf')).status == 204
  assert (await alice.put(f'{CALENDAR}c.ics', event('c'))).status == 201


async def test_the_size_of_everything_of_an_owner_is_limited(alice: Dav, limit: Any) -> None:
  limit(max_storage_mb=1)
  big = event('a', description='x' * 700_000)
  assert (await alice.put(f'{CALENDAR}a.ics', big)).status == 201
  assert (await alice.put(f'{CALENDAR}b.ics', big.replace('UID:a', 'UID:b'))).status == 507
  assert (await alice.put(f'{CALENDAR}a.ics', event('a'))).status == 204
  assert (await alice.put(f'{CALENDAR}b.ics', big.replace('UID:a', 'UID:b'))).status == 201


async def test_the_number_of_collections_is_limited(alice: Dav, limit: Any) -> None:
  limit(max_collections=3)  # everybody starts with two
  assert (await alice.request('MKCALENDAR', '/dav/calendars/alice/third/')).status == 201
  refused = await alice.request('MKCALENDAR', '/dav/calendars/alice/fourth/')
  assert (refused.status, refused.condition) == (507, 'quota-not-exceeded')


async def test_stored_properties_are_limited(alice: Dav) -> None:
  def named(name: str, value: str = 'x') -> str:
    return f'<X:{name} xmlns:X="urn:x">{value}</X:{name}>'

  assert 'HTTP/1.1 200' in (await alice.proppatch(CALENDAR, set_=named('fine'))).text
  for bad in (named('n' * 600), named('big', 'x' * 70_000), named('wide', 'é' * 40_000)):  # the last: 40 000 characters, 80 000 bytes
    assert 'HTTP/1.1 507' in (await alice.proppatch(CALENDAR, set_=bad)).text
  assert 'HTTP/1.1 507' in (await alice.proppatch(CALENDAR, set_=''.join(named(f'n{number}') for number in range(101)))).text


async def test_the_stored_size_counts_bytes_not_characters(alice: Dav, settings: Settings, db: AsyncSession) -> None:
  # a property of two-byte characters counts its bytes, as the size of objects does
  assert 'HTTP/1.1 200' in (await alice.proppatch(CALENDAR, set_='<X:big xmlns:X="urn:x">' + 'é' * 30_000 + '</X:big>')).text
  owner = await db.scalar(sa.select(DavPrincipal).where(DavPrincipal.name == 'alice'))
  stored = await db.scalar(sa.select(DeadProperty.value))
  assert owner is not None
  assert stored is not None
  assert len(stored) != len(stored.encode())  # the stored property holds characters of two bytes
  assert (await quotas.usage(db, owner.id, settings.dav)).size == len(stored.encode())


async def test_a_backslash_in_a_property_is_counted_and_breaks_nothing(alice: Dav, settings: Settings, db: AsyncSession) -> None:
  # PostgreSQL reads backslashes in a text cast to bytea as escapes: `\q` failed every later count, so every write
  # of the owner (or of a shared calendar's owner, by anybody who may write its properties) answered 400
  value = 'C:\\q\\files\\x41'
  assert 'HTTP/1.1 200' in (await alice.proppatch(CALENDAR, set_=f'<X:path xmlns:X="urn:x">{value}</X:path>')).text
  assert (await alice.put(f'{CALENDAR}a.ics', event('a'))).status == 201
  owner = await db.scalar(sa.select(DavPrincipal).where(DavPrincipal.name == 'alice'))
  assert owner is not None
  item_size = await db.scalar(sa.select(Item.size).where(Item.name == 'a.ics'))
  stored = await db.scalar(sa.select(DeadProperty.value))
  assert stored is not None
  assert value in stored
  assert (await quotas.usage(db, owner.id, settings.dav)).size == (item_size or 0) + len(stored.encode())


async def test_copying_an_object_counts_its_properties(alice: Dav, limit: Any) -> None:
  limit(max_storage_mb=1)
  # an object of some 350 kB with 200 kB of properties: both fit once into 1 MiB, the copy of both does not
  assert (await alice.put(f'{CALENDAR}a.ics', event('a', description='x' * 350_000))).status == 201
  for number in range(4):
    assert 'HTTP/1.1 200' in (await alice.proppatch(f'{CALENDAR}a.ics', set_=f'<X:p{number} xmlns:X="urn:x">{"é" * 25_000}</X:p{number}>')).text
  assert (await alice.request('MKCALENDAR', '/dav/calendars/alice/other/')).status == 201  # the UID of the object is taken in its calendar

  copied = await alice.request('COPY', f'{CALENDAR}a.ics', Destination='/dav/calendars/alice/other/b.ics')
  assert (copied.status, copied.condition) == (507, 'quota-not-exceeded')


async def test_the_quota_is_read_again_after_the_checks(alice: Dav, limit: Any, monkeypatch: pytest.MonkeyPatch) -> None:
  limit(max_storage_mb=1)
  real = ical.validate
  filled = False

  def filling(text: str, **kwargs: Any) -> Any:
    nonlocal filled
    validated = real(text, **kwargs)
    filled = True  # as if another collection of the owner filled up during the checks of the save
    return validated

  async def growing_usage(_session: Any, _owner_id: Any, _settings: Any) -> quotas.Usage:
    return quotas.Usage(0, 2 * 1024 * 1024 if filled else 0, _settings)

  monkeypatch.setattr(ical, 'validate', filling)
  monkeypatch.setattr(quotas, 'usage', growing_usage)
  refused = await alice.put(f'{CALENDAR}a.ics', event('a'))
  assert (refused.status, refused.condition) == (507, 'quota-not-exceeded')


async def test_one_person_cannot_flood_another(alice: Dav, bob: Dav, limit: Any) -> None:
  limit(max_messages_per_day=3)
  for number in range(5):
    assert (await alice.put(f'{CALENDAR}m{number}.ics', meeting(f'm{number}'))).status == 201

  assert (await members(bob, BOB), await members(bob, INBOX)) == (3, 3)
  assert 'SCHEDULE-STATUS=5.1' in (await alice.get(f'{CALENDAR}m4.ics')).text.replace('\r\n ', '')
  assert 'SCHEDULE-STATUS=5.1' not in (await alice.get(f'{CALENDAR}m0.ics')).text.replace('\r\n ', '')

  # changes of meetings that did arrive still do, without another message
  assert (await alice.put(f'{CALENDAR}m0.ics', meeting('m0', start='20260303T090000Z', end='20260303T100000Z'))).status == 204
  assert '20260303T090000Z' in (await bob.report(BOB, EVERYTHING)).text
  assert await members(bob, INBOX) == 3


async def test_deleting_messages_does_not_make_room_again(alice: Dav, bob: Dav, limit: Any, db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
  limit(max_messages_per_day=3)
  monkeypatch.setattr(items, 'MAX_MESSAGES', 1)  # the inbox keeps one message
  for number in range(4):
    assert (await alice.put(f'{CALENDAR}m{number}.ics', meeting(f'm{number}'))).status == 201

  assert await members(bob, INBOX) == 1  # trimmed to one
  assert (await alice.put(f'{CALENDAR}m4.ics', meeting('m4'))).status == 201
  assert 'SCHEDULE-STATUS=5.1' in (await alice.get(f'{CALENDAR}m4.ics')).text.replace('\r\n ', '')
  assert await members(bob, INBOX) == 1

  # the count of the day survives the trimming: it says three, not the one message that is left
  bob_id = await db.scalar(sa.select(DavPrincipal.id).where(DavPrincipal.name == 'bob'))
  assert bob_id is not None
  assert await db.scalar(sa.select(MessageCount.count).where(MessageCount.recipient_id == bob_id)) == 3


EVERYTHING = '<C:calendar-query><D:prop><C:calendar-data/></D:prop><C:filter><C:comp-filter name="VCALENDAR"/></C:filter></C:calendar-query>'


async def test_invitations_wait_outside_a_full_calendar(alice: Dav, bob: Dav, limit: Any) -> None:
  limit(max_objects=1)
  assert (await bob.put(f'{BOB}own.ics', event('own'))).status == 201

  assert (await alice.put(f'{CALENDAR}m.ics', meeting('m'))).status == 201

  assert await members(bob, BOB) == 1
  assert 'SCHEDULE-STATUS=5.1' in (await alice.get(f'{CALENDAR}m.ics')).text.replace('\r\n ', '')


async def test_old_messages_make_room(alice: Dav, bob: Dav, monkeypatch: pytest.MonkeyPatch) -> None:
  monkeypatch.setattr(items, 'MAX_MESSAGES', 2)
  for number in range(4):
    await alice.put(f'{CALENDAR}m{number}.ics', meeting(f'm{number}'))

  assert (await members(bob, BOB), await members(bob, INBOX)) == (4, 2)
  assert 'UID:m3' in (await bob.report(INBOX, EVERYTHING)).text


async def test_the_size_is_recorded(alice: Dav, db: AsyncSession) -> None:
  data = event('a', summary='Zoë')
  await alice.put(f'{CALENDAR}a.ics', data)
  assert await db.scalar(sa.select(Item.size)) == len(data.encode())


# --- calculation --------------------------------------------------------------------------------------------------------


async def test_calculations_leave_the_event_loop_free() -> None:
  started, release = threading.Event(), threading.Event()

  def slow() -> bool:
    started.set()
    return release.wait(10)

  task = asyncio.create_task(compute.run(slow))
  assert await asyncio.to_thread(started.wait, 10)
  release.set()  # only possible because the loop is not blocked
  assert await task


async def test_all_calculations_of_a_request_share_one_limit() -> None:
  tree = ical.parse_tree(calendar('BEGIN:VEVENT', 'UID:a', 'DTSTAMP:20260101T000000Z', 'DTSTART:20260101T000000Z', 'RRULE:FREQ=DAILY', 'END:VEVENT'))
  start = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
  ical.new_budget()
  await compute.run(ical.instances, tree, start, start + dt.timedelta(days=30))
  used = ical.budget().spent
  assert used > 0
  await compute.run(ical.instances, tree, start, start + dt.timedelta(days=30))
  assert ical.budget().spent > used

  ical.budget().spent = ical.MAX_CALCULATION + 1
  with pytest.raises(ical.TooManyInstancesError):
    await compute.run(ical.instances, tree, start, start + dt.timedelta(days=30))


async def test_a_series_too_long_to_walk_leaves_the_calendar_usable(alice: Dav, monkeypatch: pytest.MonkeyPatch) -> None:
  # one series the server accepted must never make a whole calendar fail: it is calculated for years, and
  # beyond what can be walked it is left out of the answer, which holds everything else
  now = dt.datetime.now(dt.UTC)
  stamp = '%Y%m%dT%H%M%SZ'
  start = (now - dt.timedelta(days=340)).replace(hour=0, minute=0, second=0, microsecond=0)
  dense = event('dense', start=start.strftime(stamp), end=(start + dt.timedelta(minutes=1)).strftime(stamp), rrule='FREQ=MINUTELY;INTERVAL=5')
  assert (await alice.put(f'{CALENDAR}dense.ics', dense)).status == 201
  soon = now + dt.timedelta(days=21)
  assert (await alice.put(f'{CALENDAR}other.ics', event('other', start=soon.strftime(stamp), end=(soon + dt.timedelta(hours=1)).strftime(stamp)))).status == 201
  low, high = (now + dt.timedelta(days=20)).strftime(stamp), (now + dt.timedelta(days=27)).strftime(stamp)
  query = (
    '<C:calendar-query><D:prop><D:getetag/></D:prop><C:filter><C:comp-filter name="VCALENDAR"><C:comp-filter name="VEVENT">'
    f'<C:time-range start="{low}" end="{high}"/></C:comp-filter></C:comp-filter></C:filter></C:calendar-query>'
  )

  found = await alice.report(CALENDAR, query)
  assert (found.status, 'dense.ics' in found.text, 'other.ics' in found.text) == (207, True, True)

  monkeypatch.setattr(ical, 'MAX_WALK', 50_000)  # as if years had passed
  found = await alice.report(CALENDAR, query)
  assert (found.status, 'dense.ics' in found.text, 'other.ics' in found.text) == (207, False, True)


async def test_requests_do_not_share_their_time(alice: Dav) -> None:
  await alice.put(f'{CALENDAR}a.ics', event('a', rrule='FREQ=DAILY'))
  ical.new_budget()
  ical.budget().spent = ical.MAX_CALCULATION + 1  # as if it had been created before the request
  window = '<C:time-range start="20260301T000000Z" end="20260401T000000Z"/>'
  body = f'<C:calendar-query><D:prop><D:getetag/></D:prop><C:filter><C:comp-filter name="VCALENDAR"><C:comp-filter name="VEVENT">{window}</C:comp-filter></C:comp-filter></C:filter></C:calendar-query>'
  assert (await alice.report(CALENDAR, body)).status == 207


def test_parsing_charges_the_budget_of_the_request() -> None:
  # reading the content of objects parses them in a thread, charged to the request like every calculation
  one = ('BEGIN:VEVENT', 'DTSTAMP:20260101T000000Z', 'DTSTART:20260101T000000Z', 'DTEND:20260101T010000Z', 'END:VEVENT')
  many = [line for number in range(200) for line in ('BEGIN:VEVENT', f'UID:{number}', *one[1:])]
  ical.new_budget()
  before = ical.budget().spent
  with ical.charged():
    ical.parse_tree(calendar(*many))
  assert ical.budget().spent > before


# --- input --------------------------------------------------------------------------------------------------------------


async def test_impossible_addresses_are_not_internal_errors(alice: Dav) -> None:
  assert (await alice.put(f'{CALENDAR}a.ics', event('a'))).status == 201
  bad = '<D:href>http://[</D:href>'
  found = await alice.report(CALENDAR, f'<C:calendar-multiget><D:prop><D:getetag/></D:prop>{bad}<D:href>{CALENDAR}a.ics</D:href></C:calendar-multiget>')
  assert found.status == 207
  assert 'HTTP/1.1 404' in found.text
  assert 'getetag>' in found.text
  assert (await alice.request('BIND', '/dav/calendars/alice/', f'<D:bind><D:segment>x</D:segment>{bad}</D:bind>')).status == 400
  assert (await alice.get(f'{CALENDAR}%00.ics')).status == 404
  assert (await alice.put(f'{CALENDAR}%00.ics', event('b'))).status in {403, 404}


async def test_a_search_for_people_is_limited(alice: Dav) -> None:
  one = '<D:property-search><D:prop><D:displayname/></D:prop><D:match>a</D:match></D:property-search>'
  body = '<D:principal-property-search>{}<D:prop><D:displayname/></D:prop></D:principal-property-search>'
  assert (await alice.report('/dav/principals/', body.format(one), depth='0')).status == 207
  assert (await alice.report('/dav/principals/', body.format(one * 1000), depth='0')).status == 403


def test_a_line_break_never_starts_another_property() -> None:
  text = contentlines.serialize(Component('VCARD', [Prop('URL', 'https://example.org/\r\nNOTE:injected', {'TYPE': ['HOME\r\nX-A:b']})]))
  assert [prop.name for prop in contentlines.parse(text)[0].props] == ['URL']


# --- one-time codes -----------------------------------------------------------------------------------------------------


async def test_a_one_time_code_works_once_even_at_the_same_moment(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession) -> None:
  del client  # starts the application
  database, secretbox = app.state.database, app.state.secretbox
  assert isinstance(database, Database)
  user = await make_user(db, 'zoe@example.org')
  secret, _ = await mfa.start_totp(db, secretbox, user)
  codes = await mfa.confirm_totp(db, secretbox, user, pyotp.TOTP(secret).at(time.time() - 30))
  assert codes is not None
  await db.commit()

  async def attempt(both: asyncio.Barrier, *, recovery: bool) -> bool:
    async with database.session() as session:
      # both requests have read the state from before either of them uses the code
      await session.scalars(sa.select(RecoveryCode))
      await both.wait()
      code = codes[0] if recovery else pyotp.TOTP(secret).now()
      found = await (mfa.use_recovery_code(session, user, code) if recovery else mfa.verify_totp(session, secretbox, user, code))
      await session.commit()
      return found

  for recovery in (False, True):
    both = asyncio.Barrier(2)
    assert sorted(await asyncio.gather(attempt(both, recovery=recovery), attempt(both, recovery=recovery))) == [False, True]
