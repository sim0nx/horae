"""Client address and scheme behind a reverse proxy (`X-Forwarded-For`, `X-Forwarded-Proto`).

granian reports an empty client address for Unix-socket connections, so its own proxy-header wrapper ignores the
forwarded headers there. Because the socket is only reachable by the proxy (mode 0660), connections over it are
trusted like the configured proxy addresses. The client is the right-most `X-Forwarded-For` hop that is not itself a
trusted proxy; earlier hops are client-supplied and ignored.
"""

import ipaddress
import logging
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

logger = logging.getLogger(__name__)

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


class ProxyHeadersMiddleware:
  """Rewrites `scope['client']`/`scope['scheme']` from the forwarded headers of trusted proxies.

  Args:
    app: The wrapped ASGI application.
    trusted_proxies: Addresses or networks of trusted proxies (e.g. `127.0.0.1`, `10.0.0.0/8`).
    trust_unix_socket: Whether connections over the Unix socket come from a trusted proxy.
  """

  def __init__(self, app: ASGIApp, *, trusted_proxies: tuple[str, ...], trust_unix_socket: bool) -> None:
    self.app = app
    self.networks: list[IPNetwork] = [ipaddress.ip_network(item, strict=False) for item in trusted_proxies]
    self.trust_unix_socket = trust_unix_socket
    self._warned = False

  def _trusted(self, host: str | None) -> bool:
    if host is None:
      return False
    if host == '':  # Unix-socket peer
      return self.trust_unix_socket
    try:
      address = ipaddress.ip_address(host)
    except ValueError:
      return False
    return any(address in network for network in self.networks)

  async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
    """Apply the forwarded client address and scheme when the direct peer is a trusted proxy.

    Args:
      scope: ASGI connection scope.
      receive: ASGI receive callable.
      send: ASGI send callable.
    """
    if scope['type'] in ('http', 'websocket'):
      client = scope.get('client')
      if self._trusted(client[0] if client else None):
        self._apply(scope)
      elif not self._warned and any(key == b'x-forwarded-for' for key, _ in scope.get('headers', [])):
        self._warned = True
        logger.warning(
          'X-Forwarded-For from %s is ignored: if that is your reverse proxy, add it to server.trusted_proxies; until then all users '
          'share one address, and the failed sign-ins of one delay everybody',
          client[0] if client else 'an unknown address',
        )
    await self.app(scope, receive, send)

  def _apply(self, scope: Scope) -> None:
    forwarded_for: list[str] = []
    proto = None
    for key, value in scope.get('headers', []):
      if key == b'x-forwarded-for':
        forwarded_for.extend(item.strip() for item in value.decode('latin-1').split(',') if item.strip())
      elif key == b'x-forwarded-proto' and proto is None:
        proto = value.decode('latin-1').strip().lower()
    for hop in reversed(forwarded_for):
      try:
        ipaddress.ip_address(hop)
      except ValueError:
        break  # garbage: stop rather than trust anything further left
      if not self._trusted(hop):
        scope['client'] = (hop, 0)
        break
    if proto in ('http', 'https'):
      scope['scheme'] = proto
