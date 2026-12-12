"""Tests for backend.api.proxy (client address behind the reverse proxy, incl. Unix sockets)."""

from typing import Any

import pytest

from backend.api.proxy import ProxyHeadersMiddleware

pytestmark = pytest.mark.anyio


async def resolve(client: tuple[str, int] | None, headers: dict[str, str], *, trust_unix_socket: bool = True) -> tuple[Any, str]:
  seen: dict[str, Any] = {}

  async def app(scope: Any, _receive: Any, _send: Any) -> None:
    seen.update(scope)

  middleware = ProxyHeadersMiddleware(app, trusted_proxies=('127.0.0.1', '10.0.0.0/8'), trust_unix_socket=trust_unix_socket)
  scope = {'type': 'http', 'scheme': 'http', 'client': client, 'headers': [(key.encode(), value.encode()) for key, value in headers.items()]}

  async def receive() -> dict[str, Any]:
    return {'type': 'http.request'}

  async def send(_message: Any) -> None:
    return None

  await middleware(scope, receive, send)
  return seen['client'], seen['scheme']


@pytest.mark.parametrize(
  ('peer', 'headers', 'expected'),
  [
    (('', 0), {'x-forwarded-for': '203.0.113.7', 'x-forwarded-proto': 'https'}, (('203.0.113.7', 0), 'https')),  # Unix socket
    (('127.0.0.1', 5555), {'x-forwarded-for': '203.0.113.7'}, (('203.0.113.7', 0), 'http')),
    # client-supplied entries left of the proxy's own are ignored
    (('', 0), {'x-forwarded-for': '198.51.100.1, 203.0.113.7'}, (('203.0.113.7', 0), 'http')),
    # chained trusted proxies are skipped
    (('10.1.2.3', 1), {'x-forwarded-for': '203.0.113.7, 10.9.9.9'}, (('203.0.113.7', 0), 'http')),
    # an untrusted peer cannot spoof its address
    (('192.0.2.50', 1), {'x-forwarded-for': '203.0.113.7', 'x-forwarded-proto': 'https'}, (('192.0.2.50', 1), 'http')),
    # garbage is not trusted
    (('', 0), {'x-forwarded-for': 'not-an-ip'}, (('', 0), 'http')),
    (('', 0), {'x-forwarded-proto': 'javascript'}, (('', 0), 'http')),
  ],
)
async def test_forwarded_headers(peer: tuple[str, int], headers: dict[str, str], expected: tuple[Any, str]) -> None:
  assert await resolve(peer, headers) == expected


async def test_unix_socket_trust_can_be_disabled() -> None:
  assert await resolve(('', 0), {'x-forwarded-for': '203.0.113.7'}, trust_unix_socket=False) == (('', 0), 'http')
