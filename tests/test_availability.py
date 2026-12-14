"""Calendar availability (RFC 7953): validation, free/busy, the inbox property."""

import datetime as dt

import pytest

from backend.ical import calendar as ical
from backend.ical import freebusy
from backend.ical.freebusy import BusyType, Period
from tests.dav import Dav, calendar, event

STAMP = 'DTSTAMP:20260101T000000Z'


def available(uid: str = 'a1', *lines: str, start: str = '20260105T080000Z', end: str = '20260105T170000Z') -> list[str]:
  """An AVAILABLE subcomponent."""
  return ['BEGIN:AVAILABLE', f'UID:{uid}', STAMP, f'DTSTART:{start}', f'DTEND:{end}', *lines, 'END:AVAILABLE']


def availability(*lines: str, children: list[str] | None = None) -> str:
  """A calendar object with one VAVAILABILITY; weekday hours unless other children are given."""
  inner = children if children is not None else available('a1', 'RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR')
  return calendar('BEGIN:VAVAILABILITY', 'UID:av', STAMP, *lines, *inner, 'END:VAVAILABILITY')


def test_working_hours_are_valid_and_indexed() -> None:
  found = ical.validate(availability('DTSTART:20260101T000000Z', 'DTEND:20270101T000000Z', 'PRIORITY:5', 'BUSYTYPE:BUSY-UNAVAILABLE'))
  assert found.component == 'VAVAILABILITY'
  assert found.first_start is not None
  assert found.last_end is not None
  assert found.first_start < found.last_end
  assert ical.validate(availability()).first_start is None  # no DTSTART: an open start


@pytest.mark.parametrize(
  ('text', 'message'),
  [
    (availability('DTSTART:20260101T000000Z', 'RRULE:FREQ=WEEKLY'), 'cannot have RRULE'),
    (availability('DURATION:P1W'), 'DURATION but no DTSTART'),
    (availability('DTSTART:20260101T000000Z', 'DTEND:20260201T000000Z', 'DURATION:P1W'), 'both DTEND and DURATION'),
    (availability('BUSYTYPE:FREE'), 'cannot be FREE'),
    (availability('PRIORITY:10'), 'PRIORITY'),
    (availability('DTSTART;VALUE=DATE:20260101'), 'date with a time'),
    (availability(children=['BEGIN:VEVENT', 'UID:x', STAMP, 'DTSTART:20260105T080000Z', 'END:VEVENT']), 'cannot contain VEVENT'),
    (availability(children=[line for number in range(101) for line in available(f'a{number}')]), 'at most 100'),
    (availability(children=['BEGIN:AVAILABLE', 'UID:a', STAMP, 'END:AVAILABLE']), 'needs DTSTART'),
    (availability(children=available('a', 'DURATION:PT1H')), 'both DTEND and DURATION'),
    (availability(children=available('a', start='20260105', end='20260106')), 'date with a time'),
    (availability(children=available('a', 'RRULE:FREQ=MINUTELY')), 'too dense'),
    (availability(children=available('a', 'RRULE:FREQ=DAILY;BYMONTH=2;BYMONTHDAY=30')), 'never matches'),
    (availability(children=available('a', 'RRULE:FREQ=DAILY;INTERVAL=0')), 'positive number'),
    (availability('DTSTART:20260201T000000Z', 'DTEND:20260101T000000Z'), 'before the start'),
  ],
)
def test_invalid_availability_is_refused(text: str, message: str) -> None:
  with pytest.raises(ical.InvalidCalendarError, match=message):
    ical.validate(text)


def test_overrides_of_available_series_are_allowed() -> None:
  moved = available('a1', 'RECURRENCE-ID:20260107T080000Z', start='20260107T100000Z', end='20260107T190000Z')
  ical.validate(availability(children=[*available('a1', 'RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR'), *moved]))
  twice = available('a1', 'RECURRENCE-ID:20260107T080000Z')
  with pytest.raises(ical.InvalidCalendarError, match='same instance'):
    ical.validate(availability(children=[*available('a1', 'RRULE:FREQ=DAILY'), *twice, *twice]))


# --- calculation (RFC 7953 §4, §5) ---------------------------------------------------------------------------------------

MONDAY = dt.datetime(2026, 3, 2, tzinfo=dt.UTC)
WEEKDAYS = 'RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR'


def at(day: int, hour: int) -> dt.datetime:
  """A time in the week of 2 March 2026 (day 0 is Monday)."""
  return MONDAY + dt.timedelta(days=day, hours=hour)


def busy(*texts: str, start: dt.datetime = MONDAY, end: dt.datetime | None = None) -> list[Period]:
  """The merged busy time that some availability objects mark."""
  ical.new_budget()
  return freebusy.merge(freebusy.availability_periods([ical.parse_tree(text) for text in texts], start, end or at(7, 0)))


def test_working_hours_leave_the_rest_unavailable() -> None:
  found = busy(availability())
  gaps = [(at(0, 0), at(0, 8)), *((at(day, 17), at(day + 1, 8)) for day in range(4)), (at(4, 17), at(7, 0))]
  assert found == [Period(first, last, BusyType.UNAVAILABLE) for first, last in gaps]


def test_a_higher_priority_overrides_busy_and_free_time() -> None:
  hours = availability('PRIORITY:5')
  holiday = calendar(
    'BEGIN:VAVAILABILITY', 'UID:holiday', STAMP, 'PRIORITY:1', 'BUSYTYPE:BUSY', 'DTSTART:20260304T000000Z', 'DTEND:20260305T000000Z', 'END:VAVAILABILITY'
  )
  found = busy(hours, holiday, start=at(2, 0), end=at(3, 0))
  assert found == [Period(at(2, 0), at(3, 0), BusyType.BUSY)]
  # the lower priority cannot free what the higher one marks: hours at 9 under a closed day at 1
  closed = calendar('BEGIN:VAVAILABILITY', 'UID:closed', STAMP, 'PRIORITY:1', 'END:VAVAILABILITY')
  assert busy(availability('PRIORITY:9'), closed, start=at(0, 0), end=at(1, 0)) == [Period(at(0, 0), at(1, 0), BusyType.UNAVAILABLE)]
  # no PRIORITY counts below 9
  open_day = availability('PRIORITY:9', children=available('o', start='20260302T000000Z', end='20260303T000000Z'))
  assert busy(closed.replace('PRIORITY:1', ''), open_day, start=at(0, 0), end=at(1, 0)) == []


def test_within_one_priority_the_stronger_busy_type_and_then_free_time_win() -> None:
  tentative = calendar('BEGIN:VAVAILABILITY', 'UID:t', STAMP, 'BUSYTYPE:BUSY-TENTATIVE', 'END:VAVAILABILITY')
  hard = calendar('BEGIN:VAVAILABILITY', 'UID:b', STAMP, 'BUSYTYPE:BUSY', 'DTSTART:20260302T120000Z', 'END:VAVAILABILITY')
  assert busy(tentative, hard, start=at(0, 0), end=at(1, 0)) == [Period(at(0, 0), at(0, 12), BusyType.TENTATIVE), Period(at(0, 12), at(1, 0), BusyType.BUSY)]
  # busy first, then free: the AVAILABLE time of one component frees what another of the same level marks
  free_hours = availability(children=available('f', start='20260302T080000Z', end='20260302T170000Z'))
  found = busy(hard, free_hours, start=at(0, 0), end=at(1, 0))
  assert Period(at(0, 12), at(0, 17), BusyType.BUSY) not in found
  assert found == [Period(at(0, 0), at(0, 8), BusyType.UNAVAILABLE), Period(at(0, 17), at(1, 0), BusyType.BUSY)]


def test_open_ranges_and_moved_days() -> None:
  # a VAVAILABILITY that starts on Wednesday leaves Monday and Tuesday free
  later = availability('DTSTART:20260304T000000Z')
  assert busy(later)[0] == Period(at(2, 0), at(2, 8), BusyType.UNAVAILABLE)
  # Wednesday's hours moved to 10-19
  moved = available('a1', 'RECURRENCE-ID:20260304T080000Z', start='20260304T100000Z', end='20260304T190000Z')
  found = busy(availability(children=[*available('a1', WEEKDAYS), *moved]), start=at(2, 0), end=at(3, 0))
  assert found == [Period(at(2, 0), at(2, 10), BusyType.UNAVAILABLE), Period(at(2, 19), at(3, 0), BusyType.UNAVAILABLE)]
  # hours in a timezone: 08-17 in Berlin are 07-16 UTC in March
  zoned = calendar(
    'BEGIN:VAVAILABILITY',
    'UID:z',
    STAMP,
    'BEGIN:AVAILABLE',
    'UID:z1',
    STAMP,
    'DTSTART;TZID=Europe/Berlin:20260302T080000',
    'DTEND;TZID=Europe/Berlin:20260302T170000',
    'END:AVAILABLE',
    'END:VAVAILABILITY',
  )
  assert busy(ical.with_timezones(zoned), start=at(0, 0), end=at(1, 0)) == [
    Period(at(0, 0), at(0, 7), BusyType.UNAVAILABLE),
    Period(at(0, 16), at(1, 0), BusyType.UNAVAILABLE),
  ]


# --- DAV ------------------------------------------------------------------------------------------------------------------

ALICE = '/dav/calendars/alice/'
BOB_INBOX = '/dav/calendars/bob/inbox/'
FREE_BUSY = '<C:free-busy-query><C:time-range start="20260302T000000Z" end="20260303T000000Z"/></C:free-busy-query>'


def unfolded(text: str) -> str:
  """Content lines joined again (RFC 5545 §3.1)."""
  return text.replace('\r\n ', '').replace('\n ', '')


def _outbox_request(attendee: str) -> str:
  return calendar(
    'METHOD:REQUEST',
    'BEGIN:VFREEBUSY',
    'UID:fb',
    STAMP,
    'DTSTART:20260302T000000Z',
    'DTEND:20260303T000000Z',
    'ORGANIZER:mailto:alice@example.org',
    f'ATTENDEE:{attendee}',
    'END:VFREEBUSY',
  )


@pytest.mark.anyio
async def test_the_server_announces_availability(alice: Dav) -> None:
  assert 'calendar-availability' in (await alice.request('OPTIONS', ALICE)).headers['dav']


@pytest.mark.anyio
async def test_availability_in_a_calendar_counts_in_its_free_busy(alice: Dav) -> None:
  url = f'{ALICE}hours/'
  body = '<C:mkcalendar><D:set><D:prop><C:supported-calendar-component-set><C:comp name="VAVAILABILITY"/></C:supported-calendar-component-set></D:prop></D:set></C:mkcalendar>'
  assert (await alice.request('MKCALENDAR', url, body)).status == 201
  assert (await alice.put(f'{url}hours.ics', availability('PRIORITY:5'))).status == 201

  answer = await alice.report(url, FREE_BUSY)
  assert answer.status == 200
  assert 'FREEBUSY;FBTYPE=BUSY-UNAVAILABLE:20260302T000000Z/20260302T080000Z,20260302T170000Z/20260303T000000Z' in unfolded(answer.text)

  # RFC 7953 §7.2.2: an availability without an end reaches every later window, none before its start
  def query(start: str, end: str) -> str:
    return (
      '<C:calendar-query><D:prop><D:getetag/></D:prop><C:filter><C:comp-filter name="VCALENDAR"><C:comp-filter name="VAVAILABILITY">'
      f'<C:time-range start="{start}" end="{end}"/></C:comp-filter></C:comp-filter></C:filter></C:calendar-query>'
    )

  dated = availability('DTSTART:20260101T000000Z', 'PRIORITY:5')
  assert (await alice.put(f'{url}hours.ics', dated)).status == 204
  assert (await alice.report(url, query('20300101T000000Z', '20300102T000000Z'))).hrefs == [f'{url}hours.ics']
  assert (await alice.report(url, query('20250101T000000Z', '20250102T000000Z'))).hrefs == []


@pytest.mark.anyio
async def test_the_inbox_property_counts_for_the_owner(alice: Dav, bob: Dav) -> None:
  hours = availability()
  stored = await bob.proppatch(BOB_INBOX, set_=f'<C:calendar-availability>{hours}</C:calendar-availability>')
  assert 'HTTP/1.1 200' in stored.text, stored.text
  assert 'calendar-availability' not in (await bob.request('PROPFIND', BOB_INBOX, '<D:propfind><D:allprop/></D:propfind>', Depth='0')).text
  assert 'BEGIN:VAVAILABILITY' in (await bob.propfind(BOB_INBOX, 'C:calendar-availability')).text

  answer = await alice.request('POST', f'{ALICE}outbox/', _outbox_request('mailto:bob@example.org'), Content_Type='text/calendar')
  data = unfolded(answer.texts('//C:calendar-data')[0])
  assert 'FBTYPE=BUSY-UNAVAILABLE' in data
  assert '20260302T170000Z/20260303T000000Z' in data

  # Apple's older name means the same; removing it ends the hours
  assert 'BEGIN:VAVAILABILITY' in (await bob.propfind(BOB_INBOX, 'CS:calendar-availability')).text
  assert 'HTTP/1.1 200' in (await bob.proppatch(BOB_INBOX, remove='<C:calendar-availability/>')).text
  answer = await alice.request('POST', f'{ALICE}outbox/', _outbox_request('mailto:bob@example.org'), Content_Type='text/calendar')
  assert 'BUSY-UNAVAILABLE' not in answer.texts('//C:calendar-data')[0]


@pytest.mark.anyio
async def test_the_inbox_property_is_checked(alice: Dav, bob: Dav) -> None:
  event_text = calendar('BEGIN:VEVENT', 'UID:e', STAMP, 'DTSTART:20260302T090000Z', 'END:VEVENT')
  for bad in (event_text, availability('BUSYTYPE:FREE'), 'not a calendar'):
    answer = await bob.proppatch(BOB_INBOX, set_=f'<C:calendar-availability>{bad}</C:calendar-availability>')
    assert 'HTTP/1.1 403' in answer.text, bad
  # only on an inbox, and only by whoever may write its properties
  assert (
    'HTTP/1.1 200' not in (await bob.proppatch('/dav/calendars/bob/default/', set_=f'<C:calendar-availability>{availability()}</C:calendar-availability>')).text
  )
  assert 'HTTP/1.1 200' not in (await alice.proppatch(BOB_INBOX, set_=f'<C:calendar-availability>{availability()}</C:calendar-availability>')).text


@pytest.mark.anyio
async def test_people_still_receive_invitations_outside_their_hours(alice: Dav, bob: Dav) -> None:
  assert 'HTTP/1.1 200' in (await bob.proppatch(BOB_INBOX, set_=f'<C:calendar-availability>{availability()}</C:calendar-availability>')).text
  late = event('late', start='20260302T200000Z', end='20260302T210000Z', organizer='mailto:alice@example.org', attendee='mailto:bob@example.org')
  assert (await alice.put(f'{ALICE}default/late.ics', late)).status == 201
  delivered = await bob.propfind('/dav/calendars/bob/default/', 'D:getetag', depth='1')
  assert len(delivered.hrefs) == 2  # the calendar and the invitation, which waits for bob's answer
  copy = (await bob.get(delivered.hrefs[1])).text.replace('\r\n ', '')
  assert 'DECLINED' not in copy
  assert 'ACCEPTED' not in copy
