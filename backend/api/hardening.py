"""HTTP hardening middleware: security headers on every response and request size limits.

HSTS is deliberately not set here: it belongs to the TLS-terminating proxy.
"""

import re
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

import starlette.exceptions
from starlette.routing import Match

from backend.ical import calendar as ical
from backend.settings import Settings

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

# set on every response unless the handler already chose a value (the SPA sends its own CSP)
DEFAULT_HEADERS: dict[bytes, bytes] = {
  b'x-content-type-options': b'nosniff',
  b'referrer-policy': b'no-referrer',
  b'x-frame-options': b'DENY',
  b'cross-origin-opener-policy': b'same-origin',
  b'cross-origin-resource-policy': b'same-origin',
  # WebAuthn (publickey-credentials-*) keeps its default (same origin)
  b'permissions-policy': b'camera=(), microphone=(), geolocation=(), payment=(), usb=(), serial=(), bluetooth=(), interest-cohort=()',
  b'content-security-policy': b"default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
}
# API answers can contain personal data: never store them in shared or browser caches unless the handler says otherwise
API_CACHE_CONTROL = (b'cache-control', b'no-store')
API_PREFIX = '/api/'
DOCS_PATHS = ('/api/docs', '/api/openapi.json')
IMPORT_PATH = re.compile(r'^/api/v1/collections/[^/]+/import$')


class SecurityHeadersMiddleware:
  """Adds the default security headers (pure ASGI, does not buffer bodies).

  Args:
    app: The wrapped ASGI application.
  """

  def __init__(self, app: ASGIApp) -> None:
    self.app = app

  async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
    """Add missing headers to the response start message.

    Args:
      scope: ASGI connection scope.
      receive: ASGI receive callable.
      send: ASGI send callable.
    """
    if scope['type'] != 'http':
      await self.app(scope, receive, send)
      return
    path = str(scope['path'])
    is_api = path.startswith(API_PREFIX)
    is_docs = path.startswith(DOCS_PATHS)  # Swagger UI (debug only) loads its own scripts

    async def with_headers(message: Message) -> None:
      if message['type'] == 'http.response.start':
        headers: list[tuple[bytes, bytes]] = list(message.get('headers', []))
        present = {name.lower() for name, _ in headers}
        for name, value in DEFAULT_HEADERS.items():
          if name not in present and not (is_docs and name == b'content-security-policy'):
            headers.append((name, value))
        if is_api and b'cache-control' not in present:
          headers.append(API_CACHE_CONTROL)
        message['headers'] = headers
      await send(message)

    await self.app(scope, receive, with_headers)


class CalculationTimeMiddleware:
  """Gives every request its own time for calculating recurring events (`ical.MAX_CALCULATION`).

  Args:
    app: The wrapped ASGI application.
  """

  def __init__(self, app: ASGIApp) -> None:
    self.app = app

  async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
    """Start counting, then pass the request on.

    Args:
      scope: ASGI connection scope.
      receive: ASGI receive callable.
      send: ASGI send callable.
    """
    if scope['type'] == 'http':
      ical.new_budget()
    await self.app(scope, receive, send)


class RequestTooLargeError(starlette.exceptions.HTTPException):
  """413 raised while the body is read; FastAPI passes HTTPExceptions through its body parsing unchanged.

  Args:
    limit: The exceeded limit in bytes, reported in the problem detail.
  """

  def __init__(self, limit: int) -> None:
    super().__init__(413, f'the request body exceeds {limit} bytes')


def _has_route(scope: Scope) -> bool:
  """Whether a route of the app takes this method and path (`scope['app']` is set by Starlette before the middleware).

  Args:
    scope: ASGI connection scope.

  Returns:
    True if a route matches fully, or if the routes cannot be inspected.
  """
  app = scope.get('app')
  routes = getattr(getattr(app, 'router', None), 'routes', None)
  if routes is None:
    return True  # cannot tell: keep the strict behaviour
  return any(route.matches(scope)[0] is Match.FULL for route in routes)


class RequestSizeLimitMiddleware:
  """Rejects bodies over the limit: early from Content-Length, otherwise while streaming (chunked uploads).

  A request that no route takes is passed on even when its declared body is too large: the router answers 404 or 405
  without reading the body (reading it would still fail with 413). A wrong URL then says so, instead of a misleading
  413 from the general limit, which applies because only the real import path gets the import limit.

  Args:
    app: The wrapped ASGI application.
    settings_getter: Returns the live settings (limits are read per request).
  """

  def __init__(self, app: ASGIApp, settings_getter: Callable[[], Settings]) -> None:
    self.app = app
    self.settings_getter = settings_getter

  def _limit(self, scope: Scope) -> int:
    limits = self.settings_getter().limits
    if scope['method'] == 'POST' and IMPORT_PATH.match(scope['path']):
      return limits.max_import_mb * 1024 * 1024
    return limits.max_body_kb * 1024

  async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
    """Check the declared length, then count the bytes actually received.

    Args:
      scope: ASGI connection scope.
      receive: ASGI receive callable.
      send: ASGI send callable.
    """
    if scope['type'] != 'http':
      await self.app(scope, receive, send)
      return
    limit = self._limit(scope)
    declared = dict(scope.get('headers', [])).get(b'content-length')
    if declared is not None and declared.isdigit() and int(declared) > limit and _has_route(scope):
      await self._reject(send, limit)
      return

    received = 0

    async def counting_receive() -> Message:
      nonlocal received
      message = await receive()
      if message['type'] == 'http.request':
        received += len(message.get('body', b''))
        if received > limit:
          raise RequestTooLargeError(limit)
      return message

    await self.app(scope, counting_receive, send)

  @staticmethod
  async def _reject(send: Send, limit: int) -> None:
    body = b'{"type":"about:blank","title":"Payload Too Large","status":413,"detail":"the request body exceeds %d bytes"}' % limit
    await send(
      {
        'type': 'http.response.start',
        'status': 413,
        'headers': [(b'content-type', b'application/problem+json'), (b'content-length', str(len(body)).encode()), (b'connection', b'close')],
      }
    )
    await send({'type': 'http.response.body', 'body': body})
