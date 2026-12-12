"""CalDAV: calendars, validation, queries, free/busy, scheduling (RFC 4791, RFC 6638)."""

import datetime as dt

import httpx2
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from backend.dav.privileges import LEVEL_PRIVILEGES, AccessLevel
from backend.db.models import BookingPolicy, DavPrincipalKind, GranteeKind
from backend.services import collections, principals
from tests.dav import Answer, Dav, calendar, event

pytestmark = pytest.mark.anyio

CALENDAR = '/dav/calendars/alice/default/'
BOB = '/dav/calendars/bob/default/'
LUXEMBOURG = (
  'BEGIN:VTIMEZONE',
  'TZID:Europe/Luxembourg',
  'BEGIN:STANDARD',
  'DTSTART:19701025T030000',
  'RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU',
  'TZOFFSETFROM:+0200',
  'TZOFFSETTO:+0100',
  'END:STANDARD',
  'BEGIN:DAYLIGHT',
  'DTSTART:19700329T020000',
  'RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU',
  'TZOFFSETFROM:+0100',
  'TZOFFSETTO:+0200',
  'END:DAYLIGHT',
  'END:VTIMEZONE',
)


def series(uid: str = 'weekly', *extra: str) -> str:
  """A weekly event over the change to daylight saving time, with one moved and one cancelled instance."""
  return calendar(
    *LUXEMBOURG,
    'BEGIN:VEVENT',
    f'UID:{uid}',
    'DTSTAMP:20260101T000000Z',
    'DTSTART;TZID=Europe/Luxembourg:20260316T100000',
    'DTEND;TZID=Europe/Luxembourg:20260316T110000',
    'RRULE:FREQ=WEEKLY;COUNT=5',
    'EXDATE;TZID=Europe/Luxembourg:20260406T100000',
    'SUMMARY:Weekly',
    *extra,
    'END:VEVENT',
    'BEGIN:VEVENT',
    f'UID:{uid}',
    'DTSTAMP:20260101T000000Z',
    'RECURRENCE-ID;TZID=Europe/Luxembourg:20260323T100000',
    'DTSTART;TZID=Europe/Luxembourg:20260324T140000',
    'DTEND;TZID=Europe/Luxembourg:20260324T150000',
    'SUMMARY:Moved',
    *extra,
    'END:VEVENT',
  )


# --- calendars ----------------------------------------------------------------------------------------------------------


async def test_mkcalendar_with_properties(alice: Dav) -> None:
  url = '/dav/calendars/alice/work/'
  body = (
    '<C:mkcalendar><D:set><D:prop><D:displayname>Work</D:displayname><C:calendar-description>Office</C:calendar-description>'
    '<C:supported-calendar-component-set><C:comp name="VTODO"/></C:supported-calendar-component-set></D:prop></D:set></C:mkcalendar>'
  )
  assert (await alice.request('MKCALENDAR', url, body)).status == 201

  stored = await alice.propfind(url, 'D:displayname', 'C:calendar-description', 'C:supported-calendar-component-set', 'CS:getctag')
  assert (stored.texts('//D:displayname'), stored.texts('//C:calendar-description')) == (['Work'], ['Office'])
  assert [node.get('name') for node in stored.find('//C:comp')] == ['VTODO']
  refused = await alice.put(f'{url}a.ics', event('a'))
  assert (refused.status, refused.condition) == (403, 'supported-calendar-component')
  assert (await alice.request('MKCALENDAR', '/dav/addressbooks/alice/work/')).status == 405


async def test_the_calendar_that_receives_invitations_cannot_be_deleted(alice: Dav) -> None:
  refused = await alice.request('DELETE', CALENDAR)
  assert (refused.status, refused.condition) == (403, 'default-calendar-needed')

  await alice.request('MKCALENDAR', '/dav/calendars/alice/second/')
  link = '<C:schedule-default-calendar-URL><D:href>/dav/calendars/alice/second/</D:href></C:schedule-default-calendar-URL>'
  assert (await alice.proppatch('/dav/calendars/alice/inbox/', set_=link)).texts('//D:status') == ['HTTP/1.1 200 OK']
  assert (await alice.request('DELETE', CALENDAR)).status == 204


@pytest.mark.parametrize(
  ('data', 'condition'),
  [
    ('not a calendar', 'valid-calendar-data'),
    (event('a').replace('UID:a\r\n', ''), 'valid-calendar-object-resource'),
    (event('a').replace('VERSION:2.0\r\n', 'VERSION:2.0\r\nMETHOD:REQUEST\r\n'), 'valid-calendar-object-resource'),
    (event('a', start='20260302T090000Z', end='20260302T080000Z'), 'valid-calendar-data'),
    (event('a', rrule='FREQ=SECONDLY'), 'max-instances'),
    (event('a', start='19000101T000000Z', end='19000101T000500Z', rrule='FREQ=MINUTELY;INTERVAL=5'), 'max-instances'),
    (event('a', start='20000101T000000Z', end='20260101T000000Z', rrule='FREQ=DAILY'), 'max-instances'),
    (event('a', start='18000101T000000Z', end='18000101T010000Z'), 'min-date-time'),
  ],
)
async def test_invalid_objects_are_refused_with_the_precondition(alice: Dav, data: str, condition: str) -> None:
  answer = await alice.put(f'{CALENDAR}a.ics', data)

  assert (answer.status, answer.condition) == (403, condition), answer.text


async def test_a_sparse_series_from_years_ago_and_a_dense_one_from_last_month_are_stored(alice: Dav) -> None:
  # the limits are on the work of expanding: what matters is how many instances a series has since its start
  fmt = '%Y%m%dT%H%M%SZ'
  now = dt.datetime.now(dt.UTC)
  old = now - dt.timedelta(days=365 * 6)
  dense = now - dt.timedelta(days=30)
  sparse = event('old', start=old.strftime(fmt), end=(old + dt.timedelta(hours=1)).strftime(fmt), rrule='FREQ=WEEKLY;COUNT=5')
  busy = event(
    'dense',
    start=dense.strftime(fmt),
    end=(dense + dt.timedelta(minutes=5)).strftime(fmt),
    rrule='FREQ=MINUTELY;INTERVAL=5',
  )
  assert (await alice.put(f'{CALENDAR}old.ics', sparse)).status == 201
  assert (await alice.put(f'{CALENDAR}dense.ics', busy)).status == 201


async def test_the_uid_is_unique_and_constant(alice: Dav) -> None:
  await alice.put(f'{CALENDAR}a.ics', event('a'))

  duplicate = await alice.put(f'{CALENDAR}b.ics', event('a'))
  assert (duplicate.status, duplicate.condition) == (409, 'no-uid-conflict')
  assert duplicate.texts('//C:no-uid-conflict/D:href') == [f'{CALENDAR}a.ics']
  assert (await alice.put(f'{CALENDAR}a.ics', event('other'))).status == 409


# --- reports ------------------------------------------------------------------------------------------------------------


def query(inner: str, data: str = '') -> str:
  return (
    f'<C:calendar-query><D:prop><D:getetag/><C:calendar-data>{data}</C:calendar-data></D:prop>'
    f'<C:filter><C:comp-filter name="VCALENDAR">{inner}</C:comp-filter></C:filter></C:calendar-query>'
  )


def window(start: str, end: str) -> str:
  return f'<C:comp-filter name="VEVENT"><C:time-range start="{start}" end="{end}"/></C:comp-filter>'


async def test_time_range_query_knows_recurrences_and_timezones(alice: Dav) -> None:
  await alice.put(f'{CALENDAR}single.ics', event('single'))
  assert (await alice.put(f'{CALENDAR}weekly.ics', series())).status == 201

  async def found(start: str, end: str) -> list[str]:
    answer = await alice.report(CALENDAR, query(window(start, end)))
    assert answer.status == 207, answer.text
    return [url.rpartition('/')[2] for url in answer.hrefs]

  assert await found('20260302T000000Z', '20260303T000000Z') == ['single.ics']
  assert await found('20260330T080000Z', '20260330T090000Z') == ['weekly.ics']  # 10:00 is 08:00 UTC after the change
  assert await found('20260330T090000Z', '20260330T100000Z') == []
  assert await found('20260323T000000Z', '20260324T000000Z') == []  # moved away
  assert await found('20260324T130000Z', '20260324T140000Z') == ['weekly.ics']
  assert await found('20260406T000000Z', '20260407T000000Z') == []  # excluded


async def test_expand_returns_instances_in_utc(alice: Dav) -> None:
  await alice.put(f'{CALENDAR}weekly.ics', series())
  span = 'start="20260320T000000Z" end="20260401T000000Z"'

  answer = await alice.report(CALENDAR, query(window('20260320T000000Z', '20260401T000000Z'), f'<C:expand {span}/>'))

  data = answer.texts('//C:calendar-data')[0]
  assert data.count('BEGIN:VEVENT') == 2
  assert 'DTSTART:20260324T130000Z' in data
  assert 'RECURRENCE-ID:20260323T090000Z' in data
  assert 'DTSTART:20260330T080000Z' in data
  assert 'RRULE' not in data
  assert 'VTIMEZONE' not in data


async def test_property_filters_and_partial_retrieval(alice: Dav) -> None:
  await alice.put(f'{CALENDAR}a.ics', event('a', summary='Planning', location='Room 1'))
  await alice.put(f'{CALENDAR}b.ics', event('b', summary='Lunch'))
  match = '<C:comp-filter name="VEVENT"><C:prop-filter name="SUMMARY"><C:text-match>plan</C:text-match></C:prop-filter></C:comp-filter>'
  missing = '<C:comp-filter name="VEVENT"><C:prop-filter name="LOCATION"><C:is-not-defined/></C:prop-filter></C:comp-filter>'

  only_uid = '<C:comp name="VCALENDAR"><C:comp name="VEVENT"><C:prop name="UID"/></C:comp></C:comp>'
  answer = await alice.report(CALENDAR, query(match, only_uid))
  assert answer.hrefs == [f'{CALENDAR}a.ics']
  assert 'UID:a' in answer.texts('//C:calendar-data')[0]
  assert 'SUMMARY' not in answer.texts('//C:calendar-data')[0]
  assert (await alice.report(CALENDAR, query(missing))).hrefs == [f'{CALENDAR}b.ics']


async def test_multiget_reports_missing_objects(alice: Dav) -> None:
  await alice.put(f'{CALENDAR}a.ics', event('a'))
  body = (
    f'<C:calendar-multiget><D:prop><D:getetag/><C:calendar-data/></D:prop><D:href>{CALENDAR}a.ics</D:href>'
    f'<D:href>{CALENDAR}x.ics</D:href><D:href>/dav/calendars/bob/default/a.ics</D:href></C:calendar-multiget>'
  )
  answer = await alice.report(CALENDAR, body)

  assert answer.texts('//C:calendar-data')[0].splitlines() == event('a').split()[0:0] + event('a').splitlines()
  assert answer.texts('/D:multistatus/D:response/D:status') == ['HTTP/1.1 404 Not Found'] * 2


async def test_unknown_reports_and_filters_are_refused(alice: Dav) -> None:
  assert (await alice.report(CALENDAR, '<D:version-tree/>')).condition == 'supported-report'
  bad = query(window('20260302T000000Z', '20260301T000000Z'))
  assert (await alice.report(CALENDAR, bad)).condition == 'valid-filter'
  collation = query('<C:comp-filter name="VEVENT"><C:prop-filter name="UID"><C:text-match collation="x">a</C:text-match></C:prop-filter></C:comp-filter>')
  assert (await alice.report(CALENDAR, collation)).condition == 'supported-collation'


async def test_free_busy_query(alice: Dav) -> None:
  await alice.put(f'{CALENDAR}a.ics', event('a'))
  await alice.put(f'{CALENDAR}b.ics', event('b', start='20260302T093000Z', end='20260302T110000Z'))
  await alice.put(f'{CALENDAR}c.ics', event('c', start='20260302T120000Z', end='20260302T130000Z', transp='TRANSPARENT'))
  await alice.put(f'{CALENDAR}d.ics', event('d', start='20260302T140000Z', end='20260302T150000Z', status='TENTATIVE'))

  body = '<C:free-busy-query><C:time-range start="20260302T000000Z" end="20260303T000000Z"/></C:free-busy-query>'
  answer = await alice.report(CALENDAR, body)

  assert answer.headers['content-type'].startswith('text/calendar')
  lines = [line for line in answer.text.splitlines() if line.startswith('FREEBUSY')]
  assert lines == ['FREEBUSY:20260302T090000Z/20260302T110000Z', 'FREEBUSY;FBTYPE=BUSY-TENTATIVE:20260302T140000Z/20260302T150000Z']


# --- scheduling ---------------------------------------------------------------------------------------------------------


def meeting(uid: str, *, partstat: str = 'NEEDS-ACTION', start: str = '20260302T090000Z', end: str = '20260302T100000Z', guest: str = 'bob@example.org') -> str:
  return calendar(
    'BEGIN:VEVENT',
    f'UID:{uid}',
    'DTSTAMP:20260101T000000Z',
    f'DTSTART:{start}',
    f'DTEND:{end}',
    'SUMMARY:Meeting',
    'ORGANIZER;CN=Alice:mailto:alice@example.org',
    'ATTENDEE;PARTSTAT=ACCEPTED:mailto:alice@example.org',
    f'ATTENDEE;PARTSTAT={partstat};RSVP=TRUE:mailto:{guest}',
    'END:VEVENT',
  )


async def members(client: Dav, url: str) -> list[str]:
  return (await client.propfind(url, 'D:getetag', depth='1')).hrefs[1:]


async def test_an_invitation_its_answer_and_its_cancellation(alice: Dav, bob: Dav) -> None:
  sent = await alice.put(f'{CALENDAR}m.ics', meeting('m'))
  assert sent.status == 201
  assert 'etag' not in sent.headers  # the server added SCHEDULE-STATUS, so the client has to read the object again
  assert 'SCHEDULE-STATUS' in (await alice.get(f'{CALENDAR}m.ics')).text

  # Bob finds the event in his calendar and the message in his inbox
  invitation = (await members(bob, BOB))[0]
  assert len(await members(bob, '/dav/calendars/bob/inbox/')) == 1
  received = await bob.get(invitation)
  assert received.headers['schedule-tag']

  accepted = received.text.replace('PARTSTAT=NEEDS-ACTION', 'PARTSTAT=ACCEPTED')
  assert (await bob.put(invitation, accepted, If_Schedule_Tag_Match=received.headers['schedule-tag'])).status == 204
  organizer = (await alice.get(f'{CALENDAR}m.ics')).text.replace('\r\n ', '')
  assert [line for line in organizer.splitlines() if 'bob@' in line and 'PARTSTAT=ACCEPTED' in line]
  assert len(await members(alice, '/dav/calendars/alice/inbox/')) == 1

  # attendees cannot move the meeting
  moved = await bob.put(invitation, accepted.replace('T090000Z', 'T080000Z'))
  assert (moved.status, moved.condition) == (403, 'allowed-attendee-scheduling-object-change')

  # the organizer can, and then everybody has to answer again
  assert (await alice.put(f'{CALENDAR}m.ics', meeting('m', partstat='ACCEPTED', start='20260302T093000Z'))).status == 204
  assert 'PARTSTAT=NEEDS-ACTION' in (await bob.get(invitation)).text

  assert (await alice.request('DELETE', f'{CALENDAR}m.ics')).status == 204
  assert 'STATUS:CANCELLED' in (await bob.get(invitation)).text


async def test_deleting_an_invitation_declines_it(alice: Dav, bob: Dav) -> None:
  await alice.put(f'{CALENDAR}m.ics', meeting('m'))
  assert (await bob.request('DELETE', (await members(bob, BOB))[0])).status == 204

  assert 'PARTSTAT=DECLINED' in (await alice.get(f'{CALENDAR}m.ics')).text.replace('\r\n ', '')


async def test_an_invitation_with_a_known_uid_does_not_replace_the_meeting(alice: Dav, bob: Dav) -> None:
  assert (await alice.put(f'{CALENDAR}m.ics', meeting('board'))).status == 201
  invitation = (await members(bob, BOB))[0]  # Bob's copy of it; every attendee knows the UID

  # Bob invites Alice to his own event with the same UID, making himself its organizer
  takeover = calendar(
    'BEGIN:VEVENT',
    'UID:board',
    'DTSTAMP:20260101T000000Z',
    'DTSTART:20260302T090000Z',
    'DTEND:20260302T100000Z',
    'SUMMARY:Board meeting',
    'ORGANIZER;CN=Bob:mailto:bob@example.org',
    'ATTENDEE;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:alice@example.org',
    'END:VEVENT',
  )
  assert (await bob.put(invitation, takeover)).status == 204

  # Alice's meeting is still hers; Bob's invitation stays in her inbox
  alice_copy = (await alice.get(f'{CALENDAR}m.ics')).text.replace('\r\n ', '')
  assert 'SUMMARY:Meeting' in alice_copy
  assert 'ORGANIZER;CN=Alice:mailto:alice@example.org' in alice_copy
  assert len(await members(alice, '/dav/calendars/alice/inbox/')) == 1


async def test_external_attendees_are_marked_as_not_delivered(alice: Dav) -> None:
  await alice.put(f'{CALENDAR}m.ics', meeting('m', guest='someone@elsewhere.example'))

  assert 'SCHEDULE-STATUS=5.3' in (await alice.get(f'{CALENDAR}m.ics')).text.replace('\r\n ', '').replace('"', '')


async def test_a_room_accepts_when_it_is_free(alice: Dav, db: AsyncSession) -> None:
  await principals.create_resource(
    db,
    kind=DavPrincipalKind.ROOM,
    name='blue',
    display_name='Blue room',
    description='',
    email='blue@rooms.example.org',
    booking_policy=BookingPolicy.ACCEPT_FREE,
  )
  await db.commit()

  def attendee(answer: Answer) -> str:
    return next(line for line in answer.text.replace('\r\n ', '').splitlines() if 'blue@' in line)

  await alice.put(f'{CALENDAR}a.ics', meeting('a', guest='blue@rooms.example.org', start=soon(9), end=soon(10)))
  await alice.put(f'{CALENDAR}b.ics', meeting('b', guest='blue@rooms.example.org', start=soon(9, 30), end=soon(11)))
  assert 'PARTSTAT=ACCEPTED' in attendee(await alice.get(f'{CALENDAR}a.ics'))
  assert 'PARTSTAT=DECLINED' in attendee(await alice.get(f'{CALENDAR}b.ics'))


def soon(hour: int, minute: int = 0) -> str:
  """A time next week: rooms only look at the future."""
  day = dt.datetime.now(dt.UTC) + dt.timedelta(days=7)
  return day.replace(hour=hour, minute=minute, second=0).strftime('%Y%m%dT%H%M%SZ')


async def test_free_busy_of_others_through_the_outbox(alice: Dav, bob: Dav) -> None:
  await bob.put(f'{BOB}a.ics', event('a', summary='Secret'))
  request = calendar(
    'METHOD:REQUEST',
    'BEGIN:VFREEBUSY',
    'UID:fb',
    'DTSTAMP:20260101T000000Z',
    'DTSTART:20260302T000000Z',
    'DTEND:20260303T000000Z',
    'ORGANIZER:mailto:alice@example.org',
    'ATTENDEE:mailto:bob@example.org',
    'ATTENDEE:mailto:nobody@example.org',
    'END:VFREEBUSY',
  )
  answer = await alice.request('POST', '/dav/calendars/alice/outbox/', request, Content_Type='text/calendar')

  assert answer.status == 200, answer.text
  assert answer.texts('//C:recipient/D:href') == ['mailto:bob@example.org', 'mailto:nobody@example.org']
  assert answer.texts('//C:request-status') == ['2.0;Success', '3.7;Invalid calendar user']
  data = answer.texts('//C:calendar-data')[0]
  assert 'FREEBUSY:20260302T090000Z/20260302T100000Z' in data
  assert 'Secret' not in data


# --- private events -------------------------------------------------------------------------------------------


async def share(db: AsyncSession, owner: str, level: AccessLevel, *, grantee: str) -> None:
  """Share the default calendar of `owner` (the name of a principal)."""
  principal = await principals.by_name(db, owner)
  assert principal is not None
  scope = await collections.default_calendar(db, principal)
  assert scope is not None
  other = await principals.by_name(db, grantee)
  assert other is not None
  await collections.set_grant(db, scope, GranteeKind.PRINCIPAL, other, LEVEL_PRIVILEGES[level])
  await db.commit()


async def test_private_events_only_show_the_time_to_others(alice: Dav, bob: Dav, db: AsyncSession) -> None:
  await alice.put(f'{CALENDAR}p.ics', event('p', summary='Doctor', class_='PRIVATE').replace('CLASS-:', 'CLASS:'))
  await share(db, 'alice', AccessLevel.WRITE, grantee='bob')

  seen = await bob.get(f'{CALENDAR}p.ics')
  assert 'SUMMARY:Busy' in seen.text
  assert 'Doctor' not in seen.text
  assert seen.headers['etag'] != (await alice.get(f'{CALENDAR}p.ics')).headers['etag']
  assert 'Doctor' not in (await bob.report(CALENDAR, query(window('20260302T000000Z', '20260303T000000Z')))).text
  assert 'Doctor' not in (await bob.get(CALENDAR)).text  # the whole calendar as a file
  assert (await bob.put(f'{CALENDAR}p.ics', seen.text)).status == 403  # would erase the hidden details


async def test_free_busy_access_shows_no_events(alice: Dav, bob: Dav, db: AsyncSession) -> None:
  await alice.put(f'{CALENDAR}a.ics', event('a', summary='Planning'))
  await share(db, 'alice', AccessLevel.FREE_BUSY, grantee='bob')

  assert (await bob.get(f'{CALENDAR}a.ics')).status == 403
  assert (await bob.propfind(CALENDAR, 'D:displayname', depth='1')).hrefs == [CALENDAR]
  busy = await bob.get(f'{CALENDAR}?start=20260302T000000Z&end=20260303T000000Z')
  assert 'FREEBUSY:20260302T090000Z/20260302T100000Z' in busy.text
  assert 'Planning' not in busy.text


async def test_a_known_timezone_without_definition_is_completed(alice: Dav) -> None:
  local = event('tz').replace('DTSTART:20260302T090000Z', 'DTSTART;TZID=Europe/Luxembourg:20260302T100000')
  assert 'TZID=' in local

  created = await alice.put(f'{CALENDAR}tz.ics', local)
  assert (created.status, created.headers.get('etag')) == (201, None)  # not stored as sent (RFC 4791 §5.3.4)
  stored = (await alice.get(f'{CALENDAR}tz.ics')).text
  assert stored.count('BEGIN:VTIMEZONE') == 1
  assert stored.index('BEGIN:VTIMEZONE') < stored.index('BEGIN:VEVENT')
  again = await alice.put(f'{CALENDAR}tz.ics', stored)
  assert (again.status, 'etag' in again.headers) == (204, True)

  refused = await alice.put(f'{CALENDAR}other.ics', local.replace('Europe/Luxembourg', 'My Zone').replace('UID:tz', 'UID:other'))
  assert (refused.status, refused.condition) == (403, 'valid-calendar-data')


async def test_queries_without_an_end_find_endless_series(alice: Dav) -> None:
  """Phones ask for everything from some day on."""
  await alice.put(f'{CALENDAR}daily.ics', event('daily', rrule='FREQ=DAILY'))
  await alice.put(f'{CALENDAR}ended.ics', event('ended', rrule='FREQ=DAILY;COUNT=5'))
  await alice.put(f'{CALENDAR}leap.ics', event('leap', start='20240229T090000Z', end='20240229T100000Z', rrule='FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=29'))
  await alice.put(f'{CALENDAR}once.ics', event('once'))

  answer = await alice.report(CALENDAR, query('<C:comp-filter name="VEVENT"><C:time-range start="20260601T000000Z"/></C:comp-filter>'))

  assert answer.status == 207, answer.text
  assert {href.rpartition('/')[2] for href in answer.hrefs} == {'daily.ics', 'leap.ics'}


async def test_a_dense_series_does_not_break_the_calendar_view(alice: Dav, client: httpx2.AsyncClient) -> None:
  now = dt.datetime.now(dt.UTC)
  start, fmt = now - dt.timedelta(days=1), '%Y%m%dT%H%M%SZ'
  dense = event('dense', start=start.strftime(fmt), end=(start + dt.timedelta(minutes=5)).strftime(fmt), rrule='FREQ=MINUTELY;INTERVAL=5')
  assert (await alice.put(f'{CALENDAR}dense.ics', dense)).status == 201
  await alice.put(
    f'{CALENDAR}other.ics', event('other', start=(now + dt.timedelta(days=30)).strftime(fmt), end=(now + dt.timedelta(days=31)).strftime(fmt), summary='Other')
  )

  window = {'start': now.isoformat(), 'end': (now + dt.timedelta(days=42)).isoformat()}
  shown = await client.get('/api/v1/events', params=window, headers={'Authorization': f'Bearer {alice.token}'})

  assert shown.status_code == 200
  assert 'Other' in {row['summary'] for row in shown.json()}


@pytest.mark.parametrize(
  'rule',
  [
    'FREQ=DAILY;INTERVAL=0',  # an endless loop in the library
    'FREQ=DAILY;INTERVAL=1;INTERVAL=0',
    'FREQ=DAILY;INTERVAL=-1',
    'FREQ=DAILY;COUNT=0',
    'FREQ=DAILY;BYMONTH=2;BYMONTHDAY=30',  # never: searched up to the year 9999
    'FREQ=DAILY;BYSETPOS=2',
    'FREQ=HOURLY;INTERVAL=24;BYHOUR=3',
    'FREQ=HOURLY;BYHOUR=99',
    'FREQ=YEARLY;BYDAY=99MO',
    'FREQ=MONTHLY;BYDAY=0MO',
    'INTERVAL=2',
    'FREQ=DAILY;X',
  ],
)
@pytest.mark.parametrize('component', ['VEVENT', 'VTODO'])
async def test_rules_that_cannot_be_calculated_are_refused(rule: str, component: str, alice: Dav) -> None:
  data = event('r', start='20260302T090000Z', end='20260302T091000Z', rrule=rule).replace('VEVENT', component)

  answer = await alice.put(f'{CALENDAR}r.ics', data.replace('DTEND', 'DUE') if component == 'VTODO' else data)

  assert (answer.status, answer.condition) == (403, 'valid-calendar-data'), answer.text


@pytest.mark.parametrize(
  'rule', ['FREQ=WEEKLY;BYDAY=MO,WE;WKST=SU', 'FREQ=MONTHLY;BYDAY=-1FR', 'FREQ=YEARLY;BYDAY=53MO', 'FREQ=HOURLY;COUNT=5', 'freq=daily;byday=mo']
)
async def test_usual_rules_are_stored(rule: str, alice: Dav) -> None:
  assert (await alice.put(f'{CALENDAR}r.ics', event('r', start='20100104T090000Z', end='20100104T100000Z', rrule=rule))).status == 201


@pytest.mark.parametrize('rule', ['FREQ=MINUTELY;INTERVAL=5', 'FREQ=HOURLY'])
async def test_invitations_cannot_burden_the_calendars_of_others(rule: str, alice: Dav, bob: Dav) -> None:
  start = dt.datetime.now(dt.UTC).strftime('%Y%m%dT%H%M%SZ')
  dense = meeting('m').replace('DTSTART:20260302T090000Z', f'DTSTART:{start}').replace('DTEND:20260302T100000Z', f'DURATION:PT5M\r\nRRULE:{rule}')
  assert 'RRULE' in dense

  assert (await alice.put(f'{CALENDAR}m.ics', dense)).status == 201

  assert await members(bob, BOB) == []
  assert 'SCHEDULE-STATUS=5.1' in (await alice.get(f'{CALENDAR}m.ics')).text.replace('\r\n ', '')


ZONE = (
  'BEGIN:VTIMEZONE\r\nTZID:Evil\r\nBEGIN:STANDARD\r\nDTSTART:19000101T000000\r\nTZOFFSETFROM:+0200\r\nTZOFFSETTO:+0100\r\nRRULE:{}\r\nEND:STANDARD\r\n'
  'BEGIN:DAYLIGHT\r\nDTSTART:19000401T000000\r\nTZOFFSETFROM:+0100\r\nTZOFFSETTO:+0200\r\nRRULE:FREQ=YEARLY;BYMONTH=4;BYDAY=1SU\r\nEND:DAYLIGHT\r\nEND:VTIMEZONE\r\n'
)


@pytest.mark.parametrize('rule', ['FREQ=MINUTELY', 'FREQ=SECONDLY', 'FREQ=YEARLY;INTERVAL=0', 'FREQ=DAILY;INTERVAL=0'])
async def test_a_timezone_cannot_hang_the_server(rule: str, alice: Dav) -> None:
  """The library follows the rules of a timezone from its start on every conversion, with INTERVAL=0 for ever."""
  zone = ZONE.format(rule)
  local = event('z').replace('DTSTART:20260302T090000Z', 'DTSTART;TZID=Evil:20260302T090000').replace('DTEND:20260302T100000Z', 'DURATION:PT1H')
  stored = await alice.put(f'{CALENDAR}z.ics', local.replace('BEGIN:VEVENT', f'{zone}BEGIN:VEVENT'))
  assert (stored.status, stored.condition) == (403, 'valid-calendar-data')

  calendar_zone = f'BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:x\r\n{zone}END:VCALENDAR'
  changed = await alice.proppatch(CALENDAR, set_=f'<C:calendar-timezone>{calendar_zone}</C:calendar-timezone>')
  assert 'HTTP/1.1 403' in changed.text
  asked = await alice.report(
    CALENDAR,
    query(window('20260302T000000Z', '20260303T000000Z')).replace('</C:calendar-query>', f'<C:timezone>{calendar_zone}</C:timezone></C:calendar-query>'),
  )
  assert (asked.status, asked.condition) == (403, 'valid-calendar-data')


async def test_the_usual_timezone_definitions_are_stored(alice: Dav) -> None:
  zone = ZONE.format('FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU').replace('19000101T000000', '16010101T000000')  # as Outlook writes it
  local = event('z').replace('DTSTART:20260302T090000Z', 'DTSTART;TZID=Evil:20260302T090000').replace('DTEND:20260302T100000Z', 'DURATION:PT1H')

  assert (await alice.put(f'{CALENDAR}z.ics', local.replace('BEGIN:VEVENT', f'{zone}BEGIN:VEVENT'))).status == 201


async def test_free_busy_times_for_ever_are_refused_quickly(alice: Dav) -> None:
  await alice.put(f'{CALENDAR}a.ics', event('a', rrule='FREQ=DAILY'))

  answer = await alice.report(CALENDAR, '<C:free-busy-query><C:time-range start="20260101T000000Z" end="99991231T000000Z"/></C:free-busy-query>')

  assert (answer.status, answer.condition) == (403, 'max-instances')


async def test_a_filter_has_a_limited_size(alice: Dav) -> None:
  condition = '<C:comp-filter name="VEVENT"><C:prop-filter name="SUMMARY"><C:text-match negate-condition="yes">x</C:text-match></C:prop-filter></C:comp-filter>'
  body = (
    f'<C:calendar-query><D:prop><D:getetag/></D:prop><C:filter><C:comp-filter name="VCALENDAR">{condition * 400}</C:comp-filter></C:filter></C:calendar-query>'
  )

  answer = await alice.report(CALENDAR, body)

  assert (answer.status, answer.condition) == (403, 'valid-filter')


async def test_free_busy_can_be_withdrawn(alice: Dav, bob: Dav) -> None:
  await bob.put(f'{BOB}a.ics', event('a'))
  request = (
    'BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:x\r\nMETHOD:REQUEST\r\nBEGIN:VFREEBUSY\r\nUID:f\r\nDTSTAMP:20260101T000000Z\r\nDTSTART:20260302T000000Z\r\n'
    'DTEND:20260303T000000Z\r\nORGANIZER:mailto:alice@example.org\r\nATTENDEE:mailto:bob@example.org\r\nEND:VFREEBUSY\r\nEND:VCALENDAR\r\n'
  )

  async def ask() -> str:
    return (await alice.request('POST', '/dav/calendars/alice/outbox/', request.encode(), Content_Type='text/calendar')).text

  assert 'FREEBUSY:20260302T090000Z' in await ask()

  assert (await bob.request('ACL', '/dav/principals/bob/', '<D:acl/>')).status == 200
  answer = await ask()
  assert '3.8;No authority' in answer
  assert 'FREEBUSY:' not in answer
