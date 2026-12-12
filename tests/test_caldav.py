"""CalDAV: calendars, validation, queries, free/busy, scheduling (RFC 4791, RFC 6638)."""

import datetime as dt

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
    (event('a', start='18000101T000000Z', end='18000101T010000Z'), 'min-date-time'),
  ],
)
async def test_invalid_objects_are_refused_with_the_precondition(alice: Dav, data: str, condition: str) -> None:
  answer = await alice.put(f'{CALENDAR}a.ics', data)

  assert (answer.status, answer.condition) == (403, condition), answer.text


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
