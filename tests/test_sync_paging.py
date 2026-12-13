"""`sync-collection` in pages: a truncated answer can stop inside one change (RFC 6578 §3.6)."""

import urllib.parse

import fastapi
import httpx2
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import Collection, CollectionKind, DavPrincipal, Item
from backend.services import items, users
from backend.settings import Settings
from tests.conftest import act_as
from tests.dav import Answer, Dav, calendar, event

pytestmark = pytest.mark.anyio

CALENDAR = '/dav/calendars/alice/default/'
PAGE = (
  '<D:sync-collection><D:sync-token>{token}</D:sync-token><D:sync-level>1</D:sync-level>'
  '<D:limit><D:nresults>{size}</D:nresults></D:limit><D:prop><D:getetag/></D:prop></D:sync-collection>'
)


async def _page(alice: Dav, token: str, size: int) -> tuple[list[str], str, bool]:
  answer: Answer = await alice.report(CALENDAR, PAGE.format(token=token, size=size), depth='0')
  assert answer.status == 207, answer.text
  hrefs = answer.hrefs
  return [href.removeprefix(CALENDAR) for href in hrefs if href != CALENDAR], answer.texts('/D:multistatus/D:sync-token')[0], CALENDAR in hrefs


async def _all_pages(alice: Dav, token: str, size: int) -> tuple[list[str], str]:
  seen: list[str] = []
  for _ in range(100):
    names, token, truncated = await _page(alice, token, size)
    seen += names
    if not truncated:
      return seen, token
  raise AssertionError('the pages do not end')


async def _default_calendar(db: AsyncSession) -> Collection:
  owner = await db.scalar(sa.select(DavPrincipal.id).where(DavPrincipal.name == 'alice'))
  found = await db.scalar(sa.select(Collection).where(Collection.owner_id == owner, Collection.name == 'default', Collection.kind == CollectionKind.CALENDAR))
  assert found is not None
  return found


async def test_an_import_reaches_the_client_page_by_page(alice: Dav, app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession) -> None:
  # an import stores all its objects under one change number; a page that ends inside it used to return a token
  # past all of them, and the rest never reached the client
  lines = [line for number in range(12) for line in event(f'imp{number:02}').splitlines()[3:-1]]
  act_as(app, await users.find_user_by_email(db, 'alice@example.org'))
  own = next(row['id'] for row in (await client.get('/api/v1/collections')).json() if row['kind'] == 'calendar')
  assert (await client.post(f'/api/v1/collections/{own}/import', content=calendar(*lines))).json()['created'] == 12

  seen, token = await _all_pages(alice, '', 5)
  assert len(seen) == len(set(seen)) == 12
  assert (await _page(alice, token, 5))[:2] == ([], token)  # nothing new, and the token stays


async def test_a_page_continues_by_name_in_byte_order(alice: Dav, db: AsyncSession, settings: Settings) -> None:
  # names of one change are ordered by their bytes, on both databases; a collation of the database ("B" between
  # "a" and "b") would skip or repeat names across pages
  row = await _default_calendar(db)
  seq = await items.lock_collection(db, row)
  names = ['b.ics', 'B.ics', 'ä.ics', 'a.ics', 'Z.ics', '%20.ics']
  for name in names:
    await items.store(db, row, name, event(name), seq=seq, settings=settings.dav, existing=None)
  await db.commit()

  for size in (1, 2, 4):
    seen, _token = await _all_pages(alice, '', size)
    decoded = [urllib.parse.unquote(name) for name in seen]
    assert decoded == sorted(names, key=lambda name: name.encode()), size


async def test_a_removal_inside_a_change_is_reported_after_the_position(alice: Dav, db: AsyncSession, settings: Settings) -> None:
  row = await _default_calendar(db)
  seq = await items.lock_collection(db, row)
  for name in ('a.ics', 'b.ics', 'c.ics', 'd.ics'):
    await items.store(db, row, name, event(name), seq=seq, settings=settings.dav, existing=None)
  await db.commit()
  _names, token = await _all_pages(alice, '', 10)

  # one change that removes three and adds one: the client reads it two at a time
  db.expire_all()
  row = await _default_calendar(db)
  seq = await items.lock_collection(db, row)
  for name in ('a.ics', 'c.ics', 'd.ics'):
    found = await db.scalar(sa.select(Item).where(Item.collection_id == row.id, Item.name == name))
    assert found is not None
    await items.delete(db, row, found, seq=seq)
  await items.store(db, row, 'e.ics', event('e.ics'), seq=seq, settings=settings.dav, existing=None)
  await db.commit()

  seen, _token = await _all_pages(alice, token, 2)
  assert seen == ['a.ics', 'c.ics', 'd.ics', 'e.ics']


async def test_a_token_inside_a_change_is_checked(alice: Dav, db: AsyncSession, settings: Settings) -> None:
  row = await _default_calendar(db)
  seq = await items.lock_collection(db, row)
  for name in ('a.ics', 'b.ics', 'c.ics'):
    await items.store(db, row, name, event(name), seq=seq, settings=settings.dav, existing=None)
  await db.commit()
  names, token, truncated = await _page(alice, '', 2)
  assert (names, truncated) == (['a.ics', 'b.ics'], True)
  assert token == f'data:,{row.id}/{seq}/b.ics'

  prefix = f'data:,{row.id}/{seq}/'
  for bad in (prefix, f'{prefix}%ff', f'{prefix}{"x" * 300}', f'data:,{row.id}/{seq + 1}/a.ics'):
    answer = await alice.report(CALENDAR, PAGE.format(token=bad, size=2), depth='0')
    assert (answer.status, answer.condition) == (403, 'valid-sync-token'), bad

  # removals inside the change are forgotten once pruning reaches it: the position cannot be continued
  await db.execute(sa.update(Collection).where(Collection.id == row.id).values(sync_floor=seq))
  await db.commit()
  answer = await alice.report(CALENDAR, PAGE.format(token=token, size=2), depth='0')
  assert (answer.status, answer.condition) == (403, 'valid-sync-token')
