"""Response compression: zstd or gzip for text responses as negotiated, never for calendar and address objects."""

import dataclasses
import gzip
import pathlib

import anyio
import httpx2
import pytest
import zstandard
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import FileResponse
from starlette.types import Message, Receive, Scope, Send

from backend.api.compression import CompressionMiddleware, preferred_encoding
from tests.conftest import make_key, make_user
from tests.dav import event

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
  ('header', 'expected'),
  [
    ('gzip, deflate, zstd', 'zstd'),  # new clients
    ('gzip, deflate', 'gzip'),  # older clients
    ('gzip, deflate, br, zstd', 'zstd'),  # browsers
    ('zstd;q=0, gzip', 'gzip'),
    ('GZIP;q=0.5', 'gzip'),
    ('*', 'zstd'),
    ('*;q=0', None),
    ('identity', None),
    ('br', None),
    ('', None),
    ('gzip;q=bad', None),
  ],
)
def test_preferred_encoding(header: str, expected: str | None) -> None:
  assert preferred_encoding(header) == expected


@dataclasses.dataclass(frozen=True)
class Raw:
  status_code: int
  headers: httpx2.Headers
  content: bytes


async def raw(client: httpx2.AsyncClient, method: str, url: str, accept_encoding: str, body: bytes = b'', /, **headers: str) -> Raw:
  """A request whose answer is returned as sent (the test client would decode it)."""
  request = client.build_request(method, url, content=body, headers=headers | {'Accept-Encoding': accept_encoding})
  response = await client.send(request, stream=True)
  body = b''.join([chunk async for chunk in response.aiter_raw()])
  await response.aclose()
  return Raw(response.status_code, response.headers, body)


async def test_dav_answers_are_compressed_as_negotiated(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  token = await make_key(db, await make_user(db, 'alice@example.org'))
  auth = {'Authorization': f'Bearer {token}', 'Depth': '1'}

  plain = await raw(client, 'PROPFIND', '/dav/calendars/alice/', 'identity', **auth)
  assert plain.status_code == 207
  assert plain.headers.get('content-encoding') is None

  zstd = await raw(client, 'PROPFIND', '/dav/calendars/alice/', 'gzip, deflate, zstd', **auth)
  assert zstd.headers['content-encoding'] == 'zstd'
  assert 'Accept-Encoding' in zstd.headers['vary']
  assert zstandard.ZstdDecompressor().decompressobj().decompress(zstd.content) == plain.content

  gz = await raw(client, 'PROPFIND', '/dav/calendars/alice/', 'gzip, deflate', **auth)
  assert gz.headers['content-encoding'] == 'gzip'
  assert gzip.decompress(gz.content) == plain.content
  assert 'content-length' not in gz.headers  # PROPFIND Depth 1 is streamed, and so is its compression

  # an answer built whole (a report) gets the length of its compressed form
  for number in range(10):
    put = await client.put(f'/dav/calendars/alice/default/e{number}.ics', content=event(f'e{number}'), headers=auth | {'Content-Type': 'text/calendar'})
    assert put.status_code == 201
  sync = b'<D:sync-collection xmlns:D="DAV:"><D:sync-token/><D:sync-level>1</D:sync-level><D:prop><D:getetag/></D:prop></D:sync-collection>'
  whole = await raw(client, 'REPORT', '/dav/calendars/alice/default/', 'gzip', sync, **(auth | {'Depth': '0'}))
  assert whole.headers['content-encoding'] == 'gzip'
  assert int(whole.headers['content-length']) == len(whole.content)


async def test_calendar_objects_and_small_answers_are_not_compressed(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  token = await make_key(db, await make_user(db, 'alice@example.org'))
  auth = {'Authorization': f'Bearer {token}'}
  data = event('big', description='x' * 5000)
  assert (await client.put('/dav/calendars/alice/default/big.ics', content=data, headers=auth)).status_code == 201

  # a compressed representation would need another ETag than the one clients send back in If-Match
  stored = await raw(client, 'GET', '/dav/calendars/alice/default/big.ics', 'gzip, deflate, zstd', **auth)
  assert stored.headers.get('content-encoding') is None
  assert stored.content.decode() == data

  health = await raw(client, 'GET', '/healthz', 'gzip, deflate, zstd')
  assert health.headers.get('content-encoding') is None  # below the minimum size


async def test_file_responses_are_compressed_although_the_server_offers_pathsend(tmp_path: pathlib.Path) -> None:
  """granian offers `http.response.pathsend`: a FileResponse would bypass the middleware with it."""
  (tmp_path / 'app.js').write_text('console.log("horae");\n' * 200)
  sent: list[Message] = []

  async def file_app(scope: Scope, receive: Receive, send: Send) -> None:
    await FileResponse(tmp_path / 'app.js', media_type='text/javascript')(scope, receive, send)

  requested = False

  async def receive() -> Message:
    nonlocal requested
    if not requested:
      requested = True
      return {'type': 'http.request', 'body': b'', 'more_body': False}
    await anyio.sleep_forever()  # the client stays connected
    raise AssertionError

  async def send(message: Message) -> None:
    sent.append(message)

  async def get(path: str) -> list[Message]:
    nonlocal requested
    sent.clear()
    requested = False
    scope = {
      'type': 'http',
      'method': 'GET',
      'path': path,
      'headers': [(b'accept-encoding', b'zstd')],
      'extensions': {'http.response.pathsend': {}},
    }
    await CompressionMiddleware(file_app)(scope, receive, send)
    return list(sent)

  asset = await get('/assets/app.js')
  assert dict(asset[0]['headers'])[b'content-encoding'] == b'zstd'
  assert all(message['type'] != 'http.response.pathsend' for message in asset)
