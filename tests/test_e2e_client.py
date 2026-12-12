"""End to end: the real server with two workers, used by python-caldav, an independent CalDAV client.

Run with `pytest -m e2e`; on PostgreSQL too when HORAE_TEST_DATABASE_URL is set.
"""

import concurrent.futures
import datetime as dt
import zoneinfo
from collections.abc import Generator

import icalendar
import pytest
from caldav.collection import Calendar
from caldav.davclient import DAVClient
from caldav.lib import error

from tests.conftest import POSTGRES_URL
from tests.live_server import LiveServer, live_server

pytestmark = pytest.mark.e2e

LUXEMBOURG = zoneinfo.ZoneInfo('Europe/Luxembourg')
START = dt.datetime(2026, 3, 2, 9, tzinfo=LUXEMBOURG)
HOUR = dt.timedelta(hours=1)


@pytest.fixture(scope='module', params=['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)])
def server(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Generator[LiveServer]:
  folder = tmp_path_factory.mktemp('server')
  if request.param == 'sqlite':
    with live_server(folder) as running:
      yield running
  elif POSTGRES_URL is None or not POSTGRES_URL:
    pytest.skip('HORAE_TEST_DATABASE_URL not set')
  else:
    with live_server(folder, POSTGRES_URL) as running:
      yield running
  assert 'Traceback' not in (folder / 'server.log').read_text()


def connect(server: LiveServer, name: str) -> DAVClient:
  return DAVClient(f'{server.url}/dav/', username=server.email(name), password=server.passwords[name])


@pytest.fixture
def alice(server: LiveServer) -> DAVClient:
  return connect(server, 'alice')


@pytest.fixture
def bob(server: LiveServer) -> DAVClient:
  return connect(server, 'bob')


def new_calendar(client: DAVClient, request: pytest.FixtureRequest) -> Calendar:
  return client.principal().make_calendar(name=request.node.name)


def test_discovery_from_the_host_name(server: LiveServer) -> None:
  client = DAVClient(f'{server.url}/.well-known/caldav', username=server.email('alice'), password=server.passwords['alice'])

  assert 'Calendar' in {str(calendar.get_display_name()) for calendar in client.principal().calendars()}


def test_wrong_passwords_and_no_password_are_refused(server: LiveServer) -> None:
  for password in ('hor_wrong', None):
    with pytest.raises(error.AuthorizationError):
      DAVClient(f'{server.url}/dav/', username=server.email('alice'), password=password).principal()


def test_events_with_a_timezone(alice: DAVClient, request: pytest.FixtureRequest) -> None:
  calendar = new_calendar(alice, request)
  created = calendar.save_event(dtstart=START, dtend=START + HOUR, summary='Überprüfung; mit, Komma', uid='plain')

  found = calendar.event_by_uid('plain')
  component = found.icalendar_component
  assert (str(component['summary']), component['dtstart'].dt, component['dtend'].dt) == ('Überprüfung; mit, Komma', START, START + HOUR)

  component['summary'] = icalendar.vText('Changed')
  found.save()
  created.load()
  assert str(created.icalendar_component['summary']) == 'Changed'
  found.delete()
  assert calendar.events() == []


def test_a_weekly_series_is_expanded_over_the_change_to_summer_time(alice: DAVClient, request: pytest.FixtureRequest) -> None:
  calendar = new_calendar(alice, request)
  calendar.save_event(dtstart=START, dtend=START + HOUR, summary='Weekly', uid='weekly', rrule={'FREQ': 'WEEKLY', 'COUNT': 6})

  found = calendar.search(start=START + dt.timedelta(days=20), end=START + dt.timedelta(days=30), event=True, expand=True)

  starts = sorted(item.icalendar_component['dtstart'].dt.astimezone(LUXEMBOURG) for item in found)
  assert [(start.isoformat()) for start in starts] == ['2026-03-23T09:00:00+01:00', '2026-03-30T09:00:00+02:00']
  assert calendar.search(start=START + dt.timedelta(days=60), end=START + dt.timedelta(days=90), event=True) == []


def test_tasks(alice: DAVClient, request: pytest.FixtureRequest) -> None:
  calendar = new_calendar(alice, request)
  task = calendar.save_todo(summary='Write the docs', due=START, uid='task')
  assert [str(item.icalendar_component['summary']) for item in calendar.todos()] == ['Write the docs']

  task.complete()

  assert calendar.todos() == []
  assert len(calendar.todos(include_completed=True)) == 1


def test_synchronisation_reports_only_changes(alice: DAVClient, request: pytest.FixtureRequest) -> None:
  calendar = new_calendar(alice, request)
  for name in ('a', 'b'):
    calendar.save_event(dtstart=START, dtend=START + HOUR, summary=name, uid=name)
  state = calendar.objects_by_sync_token(load_objects=True)
  assert len(list(state)) == 2

  calendar.event_by_uid('a').delete()
  calendar.save_event(dtstart=START, dtend=START + HOUR, summary='c', uid='c')
  updated, deleted = state.sync()

  assert (len(list(updated)), len(list(deleted))) == (1, 1)
  assert calendar.objects_by_sync_token(sync_token=state.sync_token).sync_token == state.sync_token


def test_an_invitation_is_delivered(server: LiveServer, alice: DAVClient, bob: DAVClient, request: pytest.FixtureRequest) -> None:
  calendar = new_calendar(alice, request)
  event = icalendar.Event.new(
    summary='Invitation', start=START, end=START + HOUR, uid='invitation', organizer=icalendar.vCalAddress(f'mailto:{server.email("alice")}')
  )
  event.add('attendee', icalendar.vCalAddress(f'mailto:{server.email("bob")}'), parameters={'PARTSTAT': 'NEEDS-ACTION', 'RSVP': 'TRUE'})
  whole = icalendar.Calendar.new(subcomponents=[event])
  whole.add_missing_timezones()
  calendar.save_event(whole.to_ical().decode())

  received = next(item for own in bob.principal().calendars() for item in own.events() if str(item.icalendar_component['uid']) == 'invitation')
  received.change_attendee_status(partstat='ACCEPTED')
  received.save()

  answered = calendar.event_by_uid('invitation').icalendar_component['attendee']
  assert answered.params['PARTSTAT'] == 'ACCEPTED'


def test_calendars_of_others_are_not_accessible(alice: DAVClient, bob: DAVClient, request: pytest.FixtureRequest) -> None:
  calendar = new_calendar(alice, request)

  assert str(calendar.url) not in {str(item.url) for item in bob.principal().calendars()}
  with pytest.raises(error.DAVError):
    bob.calendar(url=calendar.url).events()


def test_many_devices_write_at_the_same_time(server: LiveServer, alice: DAVClient, request: pytest.FixtureRequest) -> None:
  calendar = new_calendar(alice, request)

  def write(number: int) -> None:
    own = connect(server, 'alice').calendar(url=calendar.url)
    own.save_event(dtstart=START, dtend=START + HOUR, summary=str(number), uid=f'parallel-{number}')

  with concurrent.futures.ThreadPoolExecutor(8) as pool:
    list(pool.map(write, range(40)))

  assert {str(item.icalendar_component['summary']) for item in calendar.events()} == {str(number) for number in range(40)}
  assert len(list(calendar.objects_by_sync_token())) == 40
