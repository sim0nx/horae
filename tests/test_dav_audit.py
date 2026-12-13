"""The audit of DAV writes: destructive operations leave a row of their own, ordinary writes count per hour."""

import json

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import AuditEvent, Collection, DavActivity, DavPrincipal
from tests.dav import Dav, event

pytestmark = pytest.mark.anyio

HOME = '/dav/calendars/alice/'
CALENDAR = '/dav/calendars/alice/default/'
OTHER = '/dav/calendars/alice/other/'
THIRD = '/dav/calendars/alice/third/'
LOCK = '<D:lockinfo><D:lockscope><D:exclusive/></D:lockscope><D:locktype><D:write/></D:locktype></D:lockinfo>'


async def _counted(db: AsyncSession) -> dict[tuple[str, str], int]:
  """The hourly activity counters, by (collection name, operation)."""
  names = {row.id: row.name for row in (await db.scalars(sa.select(Collection))).all()}
  return {(names[row.collection_id], row.operation): row.count for row in (await db.scalars(sa.select(DavActivity))).all()}


async def _actions(db: AsyncSession) -> list[str]:
  """The actions of the audit rows, in the order they were written."""
  return [row.action for row in (await db.scalars(sa.select(AuditEvent).order_by(AuditEvent.id))).all()]


async def test_writes_of_objects_count_per_hour(alice: Dav, db: AsyncSession) -> None:
  assert (await alice.put(f'{CALENDAR}a.ics', event('a'))).status == 201
  assert (await alice.put(f'{CALENDAR}b.ics', event('b'))).status == 201
  assert (await alice.put(f'{CALENDAR}a.ics', event('a', summary='New'))).status == 204
  assert (await alice.request('DELETE', f'{CALENDAR}a.ics')).status == 204

  assert (await _counted(db)) == {('default', 'PUT'): 3, ('default', 'DELETE'): 1}
  # ordinary writes get no row of their own, and the actor is known
  assert (await db.scalars(sa.select(AuditEvent))).all() == []
  actor = await db.scalar(sa.select(DavActivity.actor_id).where(DavActivity.operation == 'PUT'))
  assert actor is not None


async def test_destructive_operations_get_a_row_of_their_own(alice: Dav, bob: Dav, db: AsyncSession) -> None:
  assert (await alice.put(f'{CALENDAR}a.ics', event('a'))).status == 201
  assert (await alice.request('MKCALENDAR', THIRD)).status == 201
  assert 'HTTP/1.1 200' in (await alice.proppatch(CALENDAR, set_='<X:p xmlns:X="urn:x">v</X:p>')).text

  url = f'{CALENDAR}a.ics'
  locked = await alice.request('LOCK', url, LOCK, Timeout='Second-600')
  token = locked.headers['lock-token']
  assert locked.status == 200
  assert (await alice.request('UNLOCK', url, Lock_Token=token)).status == 204

  granted = '<D:privilege><D:read/></D:privilege>'
  ace = f'<D:ace><D:principal><D:href>/dav/principals/alice/</D:href></D:principal><D:grant>{granted}</D:grant></D:ace>'
  assert (await bob.request('ACL', '/dav/calendars/bob/default/', f'<D:acl>{ace}</D:acl>')).status == 200
  assert (await alice.request('BIND', HOME, '<D:bind><D:segment>bob-shared</D:segment><D:href>/dav/calendars/bob/default/</D:href></D:bind>')).status == 201
  assert (await alice.request('UNBIND', HOME, '<D:unbind><D:segment>bob-shared</D:segment></D:unbind>')).status == 200
  assert (await alice.request('DELETE', THIRD)).status == 204

  assert await _actions(db) == [
    'dav.mkcalendar',
    'dav.proppatch',
    'dav.lock',
    'dav.unlock',
    'dav.acl',
    'dav.bind',
    'dav.unbind',
    'dav.delete',
  ]
  events = (await db.scalars(sa.select(AuditEvent))).all()
  lock = next(row for row in events if row.action == 'dav.lock')
  proppatch = next(row for row in events if row.action == 'dav.proppatch')
  assert token.strip('<>') not in json.dumps(lock.details)  # a lock token is a secret and never ends up in the log
  assert proppatch.details == {'properties': 1}


async def test_copy_and_move_count_at_the_collections(alice: Dav, db: AsyncSession) -> None:
  assert (await alice.put(f'{CALENDAR}a.ics', event('a'))).status == 201
  assert (await alice.put(f'{CALENDAR}d.ics', event('d'))).status == 201
  assert (await alice.request('MKCALENDAR', OTHER)).status == 201

  assert (await alice.request('COPY', f'{CALENDAR}a.ics', Destination=f'{OTHER}b.ics')).status == 201
  assert (await alice.request('MOVE', f'{CALENDAR}d.ics', Destination=f'{OTHER}e.ics')).status == 201

  counted = await _counted(db)
  assert counted[('other', 'COPY')] == 1  # a copy counts at the destination alone
  assert counted[('other', 'MOVE')] == 1  # and a move at both of its ends
  assert counted[('default', 'MOVE')] == 1


async def test_a_failed_request_counts_nothing(alice: Dav, db: AsyncSession) -> None:
  assert (await alice.put('/dav/calendars/alice/nothing/a.ics', event('a'))).status == 409  # no such collection
  assert (await alice.put(f'{CALENDAR}bad.ics', 'this is not a calendar')).status >= 400
  assert 'HTTP/1.1 507' in (await alice.proppatch(CALENDAR, set_='<X:big xmlns:X="urn:x">' + 'x' * 70_000 + '</X:big>')).text
  assert (await alice.request('DELETE', f'{CALENDAR}gone.ics')).status == 404

  assert (await db.scalars(sa.select(DavActivity))).all() == []
  assert (await db.scalars(sa.select(AuditEvent))).all() == []


async def test_the_actor_of_a_request_is_the_account(alice: Dav, db: AsyncSession) -> None:
  # the counters know who acted: the principal of the API key is the user behind it
  assert (await alice.put(f'{CALENDAR}a.ics', event('a'))).status == 201
  user_id = await db.scalar(sa.select(DavPrincipal.user_id).where(DavPrincipal.name == 'alice'))
  assert user_id is not None
  assert await db.scalar(sa.select(DavActivity.actor_id)) == user_id
