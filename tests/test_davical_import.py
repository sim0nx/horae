"""`tools.davical_import`: accounts, calendars, contacts and, above all, that nobody gets more access than in DAViCal."""

import asyncio
import csv
import itertools
import os
import pathlib
import random
from collections.abc import AsyncIterator, Iterator

import psycopg
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.dav.privileges import LEVEL_PRIVILEGES, AccessLevel, Privilege
from backend.db.engine import Database
from backend.db.models import Collection, CollectionKind, DavPrincipal, Item, User, UserStatus
from backend.services import access, collections, principals, users
from backend.settings import DatabaseSettings, Settings
from tests.conftest import POSTGRES_URL, migrate
from tests.davical_sample import ALL, FREE_BUSY, READ, SCHEMA, WRITE, fill
from tools.davical_import.__main__ import main
from tools.davical_import.access import Rules, in_davical, in_horae, privileges_of, translate

pytestmark = pytest.mark.anyio


def test_usual_grants_become_sharing_levels() -> None:
  assert privileges_of(ALL) == Privilege.ALL
  assert privileges_of(READ) == LEVEL_PRIVILEGES[AccessLevel.READ]
  assert privileges_of(READ | WRITE) == LEVEL_PRIVILEGES[AccessLevel.WRITE]
  assert privileges_of(FREE_BUSY) == LEVEL_PRIVILEGES[AccessLevel.FREE_BUSY]
  assert privileges_of(0) == Privilege.NONE


def test_everybody_keeps_exactly_the_access_they_had() -> None:
  """Random grants: whatever the combination, the translated grants give every person what DAViCal gave them."""
  choice = random.Random(1)  # noqa: S311  # test data
  masks = [Privilege.NONE, *(LEVEL_PRIVILEGES[level] for level in LEVEL_PRIVILEGES)]
  groups = (101, 102, 103)
  expanded = 0
  for _ in range(3000):
    people = {person: frozenset({person, *(group for group in groups if choice.random() < 0.4)}) for person in range(1, 5)}

    def grants(chance: float) -> dict[int, Privilege]:
      return {key: choice.choice(masks) for key in itertools.chain(range(1, 5), groups) if choice.random() < chance}  # used at once

    collection = Rules(grants(0.3), choice.choice([None, None, *masks[:3]]))
    owner = Rules(grants(0.3), choice.choice(masks[:3]))
    found = translate(collection, owner, people)
    expanded += found.person_by_person

    for identities in people.values():
      assert in_horae(identities, found) == in_davical(identities, collection, owner)
    general = collection.default if collection.default is not None else owner.default
    assert general is not None
    assert found.everyone & ~general == Privilege.NONE  # accounts created later never get more than everybody had
  assert 0 < expanded < 3000


@pytest.fixture
def davical(tmp_path: pathlib.Path) -> Iterator[str]:
  """The address of a DAViCal database with the sample data."""
  if POSTGRES_URL is None or not POSTGRES_URL:
    pytest.skip('HORAE_TEST_DATABASE_URL not set')
  real = os.environ.get('HORAE_TEST_DAVICAL_URL', '')  # a database made by DAViCal itself, already filled
  if real != '':
    yield real
    return
  del tmp_path
  with psycopg.connect(POSTGRES_URL) as connection:
    connection.execute('DROP SCHEMA IF EXISTS davical CASCADE')
    connection.execute('CREATE SCHEMA davical')
    connection.execute('SET search_path TO davical')
    connection.execute(SCHEMA)
    fill(connection)
  yield f'{POSTGRES_URL}?options=-csearch_path%3Ddavical'
  with psycopg.connect(POSTGRES_URL) as connection:
    connection.execute('DROP SCHEMA davical CASCADE')


@pytest.fixture
def target(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> str:
  """An empty horae database, used by the command."""
  url = f'sqlite:///{tmp_path / "horae.db"}'
  migrate(url)
  monkeypatch.setattr('tools.davical_import.__main__.get_settings', lambda: Settings(database=DatabaseSettings(url=url)))
  return url


@pytest.fixture
async def session(target: str) -> AsyncIterator[AsyncSession]:
  database = Database(target)
  async with database.session() as opened:
    yield opened
  await database.dispose()


async def run(*arguments: str) -> int:
  return await asyncio.to_thread(main, [*arguments])


async def principal(session: AsyncSession, name: str) -> DavPrincipal:
  found = await principals.by_name(session, name)
  assert found is not None, name
  return found


async def calendar(session: AsyncSession, owner: str, name: str) -> Collection:
  query = sa.select(Collection).where(Collection.owner_id == (await principal(session, owner)).id, Collection.name == name)
  found = await session.scalar(query)
  assert found is not None, f'{owner}/{name}'
  return found


async def test_a_trial_run_changes_nothing(davical: str, session: AsyncSession, capsys: pytest.CaptureFixture[str]) -> None:
  assert await run('--source', davical) == 0

  printed = capsys.readouterr()
  assert 'users: 4' in printed.out
  assert 'trial run' in printed.err
  assert await session.scalar(sa.select(sa.func.count()).select_from(User)) == 0


async def test_accounts_calendars_and_contacts(davical: str, session: AsyncSession, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
  rejected, passwords = tmp_path / 'rejected', tmp_path / 'passwords.csv'
  assert await run('--source', davical, '--apply', '--rejected', str(rejected), '--passwords', str(passwords)) == 0
  report = capsys.readouterr().out

  anna, clara = await users.find_user_by_email(session, 'anna@example.org'), await users.find_user_by_email(session, 'clara@example.org')
  assert anna is not None
  assert clara is not None
  assert (anna.full_name, anna.status, anna.must_change_password, anna.global_permissions) == ('Anna Example', UserStatus.ACTIVE, True, frozenset())
  assert (clara.status, (await principal(session, 'clara.old')).user_id) == (UserStatus.BLOCKED, clara.id)
  assert {row['username'] for row in csv.DictReader(passwords.open())} == {'anna', 'ben', 'Clara.Old', 'dora'}
  assert passwords.stat().st_mode & 0o777 == 0o600

  home = await calendar(session, 'anna', 'home')
  assert (home.display_name, home.color, home.sort_order) == ('Anna', '#FF0000FF', 3)
  assert 'TZID:Europe/Luxembourg' in (home.timezone or '')
  assert (await calendar(session, 'anna', 'private')).transparent
  assert (await principal(session, 'anna')).default_calendar_id == (await calendar(session, 'anna', 'late')).id
  assert (await principal(session, 'ben')).default_calendar_id == (await calendar(session, 'ben', 'home')).id
  assert await collections.owned(session, await principal(session, 'dora'), CollectionKind.CALENDAR)  # had none: gets the usual ones

  found = {item.name: item for item in (await session.scalars(sa.select(Item).where(Item.collection_id == home.id))).all()}
  assert set(found) == {'plain.ics', 'zone.ics', 'stampless.ics', 'meeting.ics'}
  assert 'SUMMARY:Überprüfung' in found['plain.ics'].data
  assert 'BEGIN:VTIMEZONE' in found['zone.ics'].data
  assert 'DTSTAMP' in found['stampless.ics'].data
  assert found['plain.ics'].updated_at.year == 2021
  assert found['meeting.ics'].schedule_tag is not None
  assert found['plain.ics'].schedule_tag is None
  assert await session.scalar(sa.select(Item.name).where(Item.uid == 'secret')) == 'secret%20plan.ics'
  contacts = await calendar(session, 'anna', 'addresses')
  assert await session.scalar(sa.select(sa.func.count()).where(Item.collection_id == contacts.id)) == 2

  assert 'rejected entries: 1' in report
  assert [path.read_bytes() for path in rejected.iterdir()] == [b'BEGIN:VCALENDAR\r\nnonsense']
  for expected in (
    '/anna/home/: 1 of 5 entries',
    'access without an account to /office/holidays/',
    '2 tickets',
    '1 subscriptions',
    'ordinary users (--admins to keep them): anna',
  ):
    assert expected in report


async def test_a_name_the_server_cannot_hold_gets_a_new_one(davical: str, session: AsyncSession, capsys: pytest.CaptureFixture[str]) -> None:
  # DAViCal accepted names horae refuses (control characters); the import must not die on them
  if os.environ.get('HORAE_TEST_DAVICAL_URL', ''):
    pytest.skip('needs the sample DAViCal database, not a real one')
  with psycopg.connect(davical) as connection:
    connection.execute(
      'INSERT INTO collection (collection_id, user_no, parent_container, dav_name, dav_etag, dav_displayname, is_calendar, created, resourcetypes)'
      ' VALUES (3010, 1001, %s, %s, %s, %s, true, %s, %s)',
      ('/anna/', '/anna/bad\x01name/', '-1', 'Bad', '2020-01-01', '<DAV::collection/>'),
    )
    connection.execute(
      'INSERT INTO dav_binding (bind_id, bound_source_id, dav_owner_id, parent_container, dav_name, dav_displayname) VALUES (5004, 3002, 2004, %s, %s, %s)',
      ('/dora/', '/dora/bad\x01book/', 'Bad book'),
    )
    connection.commit()

  assert await run('--source', davical, '--apply') == 0
  report = capsys.readouterr().out
  assert 'gets the address name' in report

  calendars = await collections.owned(session, await principal(session, 'anna'), CollectionKind.CALENDAR)
  assert {row.name for row in calendars} >= {'home', 'private', 'late'}
  assert len(calendars) == 4  # the unusable name became a random one

  dora = await principal(session, 'dora')
  private = (await calendar(session, 'anna', 'private')).id
  bound = [row for row in await collections.bindings_of(session, dora, CollectionKind.CALENDAR) if row.collection_id == private]
  assert [row.name for row in bound]  # the unusable binding name became the generated one
  assert all(row.name.startswith('shared-') for row in bound)


async def test_nobody_gets_more_access_than_before(davical: str, session: AsyncSession) -> None:
  assert await run('--source', davical, '--apply') == 0

  async def level(who: str, owner: str, name: str) -> Privilege:
    caller = await access.caller_for(session, await principal(session, who))
    return await access.privileges_on(session, caller, await calendar(session, owner, name)) & (Privilege.READ | Privilege.WRITE | Privilege.WRITE_ACL)

  read, write, nothing = Privilege.READ, Privilege.READ | Privilege.WRITE, Privilege.NONE
  assert await level('dora', 'anna', 'home') == read  # through the office
  assert await level('ben', 'anna', 'home') == read  # through the managers, a group within the office
  assert await level('ben', 'anna', 'private') == nothing  # the grant on the calendar replaces that of the group
  assert await level('dora', 'anna', 'private') == read
  assert await level('dora', 'anna', 'addresses') == write
  assert await level('ben', 'anna', 'addresses') == read
  assert await level('anna', 'ben', 'home') == write | Privilege.WRITE_ACL
  assert await level('clara.old', 'ben', 'home') == Privilege.READ_FREE_BUSY
  assert await level('clara.old', 'anna', 'home') == nothing
  assert await level('clara.old', 'office', 'holidays') == read
  assert await level('dora', 'office', 'holidays') == read  # members could not write without a grant

  dora = await principal(session, 'dora')
  bound = {binding.name: (binding.collection.display_name, binding.display_name) for binding in await collections.bindings_of(session, dora)}
  of_groups = [bound.pop(name)[0] for name in list(bound) if name.startswith('shared-')]
  assert bound == {'anna': ('Anna', 'Boss'), 'ben': ('Ben', None)}
  assert of_groups == ['Holidays']  # she is a member of the office, which owns it
  assert await level('dora', 'ben', 'home') == read  # the ticket of her binding became a grant


async def test_a_second_import_is_refused(davical: str, session: AsyncSession, capsys: pytest.CaptureFixture[str]) -> None:
  assert await run('--source', davical, '--apply') == 0
  before = await session.scalar(sa.select(sa.func.count()).select_from(Item))
  await session.rollback()

  assert await run('--source', davical, '--apply') == 1
  assert 'was this imported before?' in capsys.readouterr().out
  assert await session.scalar(sa.select(sa.func.count()).select_from(Item)) == before


@pytest.mark.usefixtures('target')
async def test_the_source_must_be_a_davical_database(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
  monkeypatch.delenv('HORAE_DAVICAL_URL', raising=False)
  assert await run() == 1
  assert await run('--source', 'sqlite:///x.db') == 1
  assert 'DAViCal uses PostgreSQL' in capsys.readouterr().err
  if POSTGRES_URL is not None and POSTGRES_URL != '':
    assert await run('--source', POSTGRES_URL) == 1
    assert 'not a DAViCal database' in capsys.readouterr().err
