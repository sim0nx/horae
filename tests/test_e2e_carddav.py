"""End to end: the real server with two workers, used by vdirsyncer, an independent CardDAV client.

Run with `pytest -m e2e`; on PostgreSQL too when HORAE_TEST_DATABASE_URL is set. vdirsyncer finds address books by
discovery, lists them with PROPFIND and reads with `addressbook-multiget`.
"""

import asyncio
import json
import os
import pathlib
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import aiohttp
import pytest
from vdirsyncer import exceptions
from vdirsyncer.storage.dav import CardDAVStorage
from vdirsyncer.vobject import Item

from tests.dav import card
from tests.live_server import LiveServer

pytestmark = [
  pytest.mark.e2e,
  pytest.mark.anyio,
  pytest.mark.filterwarnings("ignore:Testing an element's truth value:DeprecationWarning"),  # in vdirsyncer itself
]

type NewBook = Callable[[], Awaitable[CardDAVStorage]]


def login(server: LiveServer, name: str) -> dict[str, str]:
  return {'url': f'{server.url}/', 'username': server.email(name), 'password': server.passwords[name]}


@pytest.fixture
async def connector() -> AsyncIterator[aiohttp.BaseConnector]:
  async with aiohttp.TCPConnector() as opened:
    yield opened


@pytest.fixture
def new_book(server: LiveServer, connector: aiohttp.BaseConnector) -> NewBook:
  """Creates an empty address book of Alice, found from the host name alone."""

  async def create() -> CardDAVStorage:
    return CardDAVStorage(**await CardDAVStorage.create_collection(f'test-{uuid.uuid4()}', connector=connector, **login(server, 'alice')))

  return create


async def listed(book: CardDAVStorage) -> dict[str, str]:
  return {href: etag async for href, etag in book.list()}


async def test_discovery_from_the_host_name(server: LiveServer, connector: aiohttp.BaseConnector, new_book: NewBook) -> None:
  created = await new_book()

  found = [item['url'] async for item in CardDAVStorage.discover(connector=connector, **login(server, 'alice'))]

  assert f'{server.url}/dav/addressbooks/alice/default/' in found
  assert f'{created.url}/' in found
  assert not [url for url in found if '/addressbooks/alice/' not in url]


async def test_wrong_passwords_are_refused(server: LiveServer, connector: aiohttp.BaseConnector) -> None:
  wrong = login(server, 'alice') | {'password': 'hor_wrong'}

  with pytest.raises(aiohttp.ClientResponseError) as caught:
    assert [item async for item in CardDAVStorage.discover(connector=connector, **wrong)] == []
  assert caught.value.status == 401


async def test_contacts_are_kept_as_sent(new_book: NewBook) -> None:
  book = await new_book()
  text = card('zoe', 'Zoë Müller-Łukasz', 'EMAIL;TYPE=work:zoe@example.org', 'NOTE:Comma\\, semicolon\\; and\\nline', 'X-CUSTOM;X-A=b:kept', 'TEL:+352 1')

  href, etag = await book.upload(Item(text))

  stored, stored_etag = await book.get(href)
  assert stored.raw.replace('\r\n', '\n') == text.replace('\r\n', '\n')
  assert stored_etag == (etag or stored_etag)
  assert await listed(book) == {href: stored_etag}


async def test_a_change_needs_the_current_version(new_book: NewBook) -> None:
  book = await new_book()
  href, _ = await book.upload(Item(card('a', 'First')))
  old = (await listed(book))[href]

  await book.update(href, Item(card('a', 'Second')), old)
  current = (await listed(book))[href]
  assert current != old
  with pytest.raises(exceptions.PreconditionFailed):
    await book.update(href, Item(card('a', 'Third')), old)
  with pytest.raises(exceptions.PreconditionFailed):
    await book.delete(href, old)
  with pytest.raises(exceptions.PreconditionFailed):
    await book.upload(Item(card('a', 'Again')))
  assert 'FN:Second' in (await book.get(href))[0].raw

  await book.delete(href, current)
  assert await listed(book) == {}
  with pytest.raises(exceptions.NotFoundError):
    await book.get(href)


async def test_many_contacts_at_once(new_book: NewBook) -> None:
  book = await new_book()
  hrefs = [href for href, _ in await asyncio.gather(*(book.upload(Item(card(f'c{number}', f'Contact {number}'))) for number in range(60)))]

  found = {href: item.uid async for href, item, _ in book.get_multi(hrefs)}

  assert found == {href: f'c{number}' for number, href in enumerate(hrefs)}
  assert set(await listed(book)) == set(hrefs)


@pytest.mark.parametrize('data', ['HAHA:YES', 'BEGIN:VCARD\r\nVERSION:3.0\r\nUID:x\r\nEND:VCARD\r\n'])
async def test_broken_contacts_are_refused(data: str, new_book: NewBook) -> None:
  book = await new_book()

  with pytest.raises((exceptions.Error, aiohttp.ClientResponseError)):
    await book.upload(Item(data))
  assert await listed(book) == {}


async def test_name_and_description_of_an_address_book(new_book: NewBook) -> None:
  book = await new_book()

  for key, value in (('displayname', 'Família & friends'), ('description', 'Everybody <we> know')):
    await book.set_meta(key, value)
    assert await book.get_meta(key) == value


async def test_address_books_of_others_are_not_accessible(server: LiveServer, connector: aiohttp.BaseConnector, new_book: NewBook) -> None:
  book = await new_book()
  await book.upload(Item(card('secret', 'Secret')))
  stranger: dict[str, Any] = login(server, 'bob') | {'url': book.url, 'connector': connector}

  with pytest.raises(aiohttp.ClientResponseError) as caught:
    await listed(CardDAVStorage(**stranger))
  assert caught.value.status == 403


def test_two_devices_are_kept_in_step(server: LiveServer, tmp_path: pathlib.Path) -> None:
  """The program itself: changes travel from one folder of contacts through the server to another one and back."""
  config = tmp_path / 'config'
  sections = [f'[general]\nstatus_path = {json.dumps(str(tmp_path / "status"))}']
  for device in ('phone', 'laptop'):
    (tmp_path / device / 'default').mkdir(parents=True)
    sections += [
      f'[pair {device}]\na = "{device}_files"\nb = "{device}_server"\ncollections = ["default"]\nconflict_resolution = "b wins"',
      f'[storage {device}_files]\ntype = "filesystem"\npath = {json.dumps(str(tmp_path / device))}\nfileext = ".vcf"',
      f'[storage {device}_server]\ntype = "carddav"\n' + '\n'.join(f'{key} = {json.dumps(value)}' for key, value in login(server, 'bob').items()),
    ]
  config.write_text('\n\n'.join(sections))
  config.chmod(0o600)

  def vdirsyncer(*arguments: str) -> None:
    command = [f'{sys.prefix}/bin/vdirsyncer', '--config', str(config), *arguments]
    result = subprocess.run(command, capture_output=True, text=True, check=False, env=os.environ | {'HOME': str(tmp_path)})  # noqa: S603  # fixed command
    assert result.returncode == 0, result.stderr

  def names(device: str) -> set[str]:
    texts = [path.read_text() for path in (tmp_path / device / 'default').glob('*.vcf')]
    return {line.removeprefix('FN:') for text in texts for line in text.splitlines() if line.startswith('FN:')}

  def file_of(device: str, uid: str) -> pathlib.Path:
    return next(path for path in (tmp_path / device / 'default').glob('*.vcf') if f'UID:{uid}' in path.read_text())

  vdirsyncer('discover')
  for uid, name in (('a', 'Ann'), ('b', 'Ben')):
    (tmp_path / 'phone' / 'default' / f'{uid}.vcf').write_text(card(uid, name))
  vdirsyncer('sync', 'phone')
  vdirsyncer('sync', 'laptop')
  assert names('laptop') == {'Ann', 'Ben'}

  file_of('laptop', 'a').write_text(card('a', 'Ann Changed'))
  file_of('laptop', 'b').unlink()
  (tmp_path / 'laptop' / 'default' / 'c.vcf').write_text(card('c', 'Cleo'))
  vdirsyncer('sync', 'laptop')
  vdirsyncer('sync', 'phone')
  assert names('phone') == names('laptop') == {'Ann Changed', 'Cleo'}
