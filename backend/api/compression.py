"""Response compression: zstd or gzip for text responses, as the client asks."""

from typing import override

import anyio.to_thread
import zstandard
from starlette.datastructures import Headers
from starlette.middleware.gzip import GZipResponder, IdentityResponder
from starlette.types import ASGIApp, Message, Receive, Scope, Send

COMPRESSIBLE = frozenset(
  {
    'application/xml',
    'text/xml',
    'text/calendar',
    'text/vcard',
    'application/calendar+json',
    'application/vcard+json',
    'application/json',
    'application/problem+json',
    'text/html',
    'text/css',
    'text/javascript',
    'application/javascript',
    'text/plain',
    'image/svg+xml',
  }
)
DAV_PREFIX = '/dav/'
MINIMUM_SIZE = 1024
GZIP_LEVEL = 5
ZSTD_LEVEL = 3
THREAD_MINIMUM_SIZE = 128 * 1024  # larger bodies are compressed in a thread, off the event loop


def preferred_encoding(accept_encoding: str) -> str | None:
  """The encoding to answer with: zstd if the client accepts it, else gzip, else none.

  Args:
    accept_encoding: The request's Accept-Encoding header.

  Returns:
    `zstd`, `gzip` or None.
  """
  accepted: dict[str, float] = {}
  for part in accept_encoding.lower().split(','):
    coding, _, params = part.strip().partition(';')
    quality = 1.0
    for param in params.split(';'):
      key, _, value = param.strip().partition('=')
      if key == 'q':
        try:
          quality = float(value)
        except ValueError:
          quality = 0.0
    if coding:
      accepted[coding.strip()] = quality
  wildcard = accepted.get('*', 0.0)
  for coding in ('zstd', 'gzip'):
    if accepted.get(coding, wildcard) > 0:
      return coding
  return None


class _OnlyCompressible(IdentityResponder):
  """Leaves media types outside `COMPRESSIBLE` untouched, and entities of the DAV tree that carry an ETag.

  A strong ETag names one exact representation, and clients compare the ETag of a GET with the one of a PROPFIND, so
  calendar and address objects go out as stored; multi-status answers (no ETag, the big ones) are compressed.

  Attributes:
    is_dav: The request is for the DAV tree.
  """

  is_dav = False

  @override
  async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
    self.is_dav = str(scope.get('path', '')).startswith(DAV_PREFIX)
    await super().__call__(scope, receive, send)

  @override
  async def send_with_compression(self, message: Message) -> None:
    if message['type'] == 'http.response.start':
      headers = Headers(raw=message.get('headers', []))
      media_type = headers.get('content-type', '').partition(';')[0].strip().lower()
      tagged = self.is_dav and 'etag' in headers
      self.exclude_content_types = () if media_type in COMPRESSIBLE and not tagged else (media_type,)
    await super().send_with_compression(message)


class _Gzip(_OnlyCompressible, GZipResponder):
  pass


class _Zstd(_OnlyCompressible):
  content_encoding = 'zstd'

  def __init__(self, app: ASGIApp) -> None:
    super().__init__(app, MINIMUM_SIZE)
    self._compressor: zstandard.ZstdCompressionObj | None = None

  @override
  async def apply_compression(self, body: bytes, *, more_body: bool) -> bytes:
    if len(body) >= THREAD_MINIMUM_SIZE:
      return await anyio.to_thread.run_sync(self._compress, body, more_body)
    return self._compress(body, more_body)

  def _compress(self, body: bytes, more_body: bool) -> bytes:  # noqa: FBT001  # called positionally by run_sync
    if self._compressor is None:
      self._compressor = zstandard.ZstdCompressor(level=ZSTD_LEVEL).compressobj()
    if more_body:
      return self._compressor.compress(body) + self._compressor.flush(zstandard.COMPRESSOBJ_FLUSH_BLOCK)
    return self._compressor.compress(body) + self._compressor.flush(zstandard.COMPRESSOBJ_FLUSH_FINISH)


PATHSEND = 'http.response.pathsend'


def _without_pathsend(scope: Scope) -> Scope:
  """The scope without the server's file shortcut.

  With `http.response.pathsend` (granian offers it) a `FileResponse` hands the server only a path, so no body passes
  the middleware and UI assets would go out uncompressed.

  Args:
    scope: ASGI connection scope.

  Returns:
    The scope to pass on.
  """
  extensions = scope.get('extensions') or {}
  if PATHSEND not in extensions:
    return scope
  return {**scope, 'extensions': {key: value for key, value in extensions.items() if key != PATHSEND}}


class CompressionMiddleware:
  """Compresses text responses with zstd or gzip, as negotiated (pure ASGI, streams stay streams).

  Args:
    app: The wrapped ASGI application.
  """

  def __init__(self, app: ASGIApp) -> None:
    self.app = app

  async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
    """Pick a responder by the request's Accept-Encoding.

    Args:
      scope: ASGI connection scope.
      receive: ASGI receive callable.
      send: ASGI send callable.
    """
    if scope['type'] != 'http' or scope['method'] == 'HEAD':
      await self.app(scope, receive, send)
      return
    encoding = preferred_encoding(Headers(scope=scope).get('accept-encoding', ''))
    if encoding is not None:
      scope = _without_pathsend(scope)
    if encoding == 'zstd':
      await _Zstd(self.app)(scope, receive, send)
    elif encoding == 'gzip':
      await _Gzip(self.app, MINIMUM_SIZE, compresslevel=GZIP_LEVEL, thread_minimum_size=THREAD_MINIMUM_SIZE)(scope, receive, send)
    else:
      await self.app(scope, receive, send)
