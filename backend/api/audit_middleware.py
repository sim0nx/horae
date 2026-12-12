"""Audit every state-changing API request in one place, including failures.

After the response is sent, one `audit_event` row is written in its own transaction with the route (action),
path parameters (target), outcome and caller. Handlers can add context via `request.state.audit_actor_label`
(e.g. the e-mail of a login attempt), `request.state.audit_target` and `request.state.audit_details` (never secrets).
"""

import logging
from collections.abc import Callable
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.auth.principal import Principal
from backend.db.base import utcnow
from backend.db.engine import Database
from backend.db.models import AuditEvent

logger = logging.getLogger(__name__)

AUDITED_METHODS = frozenset({'POST', 'PUT', 'PATCH', 'DELETE'})
API_PREFIX = '/api/v1/'
THROTTLED = 429


def _action(scope: Scope) -> str:
  route = scope.get('route')
  endpoint = getattr(route, 'endpoint', None)
  if endpoint is None:
    return f'{scope["method"].lower()} {scope["path"]}'[:64]
  return f'{endpoint.__module__.rsplit(".", 1)[-1]}.{endpoint.__name__}'[:64]


def _target(path_params: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
  if not path_params:
    return None, None, None
  if len(path_params) == 1:
    name, value = next(iter(path_params.items()))
  else:
    name, value = 'path', '/'.join(str(item) for item in path_params.values())
  return name.removesuffix('_id'), str(value)[:64] if name.endswith('_id') else None, str(value)[:320]


def _event(scope: Scope, status: int) -> AuditEvent:
  state = scope.get('state') or {}
  principal = state.get('principal')
  headers = {key.decode('latin-1').lower(): value.decode('latin-1') for key, value in scope.get('headers', [])}
  client = scope.get('client')
  target_type, target_id, target_label = state.get('audit_target') or _target(dict(scope.get('path_params') or {}))
  via = None
  if isinstance(principal, Principal):
    via = f'api_key:{principal.api_key_id}' if principal.api_key_id is not None else principal.via.value
  return AuditEvent(
    at=utcnow(),
    actor_type=principal.kind.value if isinstance(principal, Principal) else 'anonymous',
    actor_id=principal.id if isinstance(principal, Principal) else None,
    actor_label=(principal.label if isinstance(principal, Principal) else state.get('audit_actor_label')),
    via=via,
    action=_action(scope),
    target_type=target_type,
    target_id=target_id,
    target_label=target_label,
    ip=client[0] if client else None,
    user_agent=(headers.get('user-agent') or '')[:300] or None,
    success=status < 400,
    details={'status': status, **(state.get('audit_details') or {})},
  )


class AuditMiddleware:
  """Pure ASGI middleware (does not buffer or alter responses).

  Args:
    app: The wrapped application.
    database_getter: Returns the application's database.
  """

  def __init__(self, app: ASGIApp, database_getter: Callable[[], Database]) -> None:
    self.app = app
    self.database_getter = database_getter

  async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
    """Pass the request through and record it afterwards.

    Args:
      scope: ASGI connection scope.
      receive: ASGI receive channel.
      send: ASGI send channel.
    """
    if scope['type'] != 'http' or scope['method'] not in AUDITED_METHODS or not scope['path'].startswith(API_PREFIX):
      await self.app(scope, receive, send)
      return

    status = 500

    async def capture(message: Message) -> None:
      nonlocal status
      if message['type'] == 'http.response.start':
        status = int(message['status'])
      await send(message)

    try:
      await self.app(scope, receive, capture)
    finally:
      # throttled requests are already rate-limited, and refused ones of nobody in particular (no account, no login name)
      # would let anybody without an account fill the database
      state = scope.get('state') or {}
      nobody = not isinstance(state.get('principal'), Principal) and state.get('audit_actor_label') is None
      if status != THROTTLED and not (nobody and status >= 400):
        await self._record(scope, status)

  async def _record(self, scope: Scope, status: int) -> None:
    event = _event(scope, status)
    try:
      async with self.database_getter().session() as session:
        session.add(event)
        await session.commit()
    except Exception:
      logger.exception('could not write audit event %s', event.action)
