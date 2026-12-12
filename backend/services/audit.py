"""Audit log: one row per security-relevant action. Never store secrets in `details`."""

import datetime as dt
from typing import Any

import fastapi
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.principal import Principal
from backend.db.base import utcnow
from backend.db.engine import Database
from backend.db.models import AuditEvent


def _event(
  *,
  action: str,
  actor: Principal | None,
  actor_label: str | None,
  request: fastapi.Request | None,
  target_type: str | None,
  target_id: object | None,
  target_label: str | None,
  success: bool,
  details: dict[str, Any] | None,
) -> AuditEvent:
  client = request.client.host if request is not None and request.client is not None else None
  user_agent = ((request.headers.get('user-agent') or '')[:300] or None) if request is not None else None
  via = None
  if actor is not None:
    via = f'api_key:{actor.api_key_id}' if actor.api_key_id is not None else actor.via.value
  return AuditEvent(
    at=utcnow(),
    actor_type=actor.kind.value if actor is not None else 'anonymous',
    actor_id=actor.id if actor is not None else None,
    actor_label=actor.label if actor is not None else actor_label,
    via=via,
    action=action,
    target_type=target_type,
    target_id=str(target_id) if target_id is not None else None,
    target_label=target_label,
    ip=client,
    user_agent=user_agent,
    success=success,
    details=details or {},
  )


def record(
  session: AsyncSession,
  action: str,
  *,
  actor: Principal | None = None,
  actor_label: str | None = None,
  request: fastapi.Request | None = None,
  target_type: str | None = None,
  target_id: object | None = None,
  target_label: str | None = None,
  details: dict[str, Any] | None = None,
) -> None:
  """Record a successful action in the caller's transaction (it is rolled back together with a failed request).

  Args:
    session: The caller's session.
    action: What was done (e.g. `users.create_user`).
    actor: Who did it.
    actor_label: Label for anonymous actors (e.g. the e-mail of a login attempt).
    request: The request (client address and user agent).
    target_type: Kind of the affected object.
    target_id: Id of the affected object.
    target_label: Name of the affected object.
    details: Extra context (never secrets).
  """
  session.add(
    _event(
      action=action,
      actor=actor,
      actor_label=actor_label,
      request=request,
      target_type=target_type,
      target_id=target_id,
      target_label=target_label,
      success=True,
      details=details,
    )
  )


async def record_failure(
  database: Database,
  action: str,
  *,
  actor: Principal | None = None,
  actor_label: str | None = None,
  request: fastapi.Request | None = None,
  target_type: str | None = None,
  target_id: object | None = None,
  target_label: str | None = None,
  details: dict[str, Any] | None = None,
) -> None:
  """Record a failed attempt in its own transaction (the request is rolled back).

  Callers must hold no write transaction (SQLite allows one writer at a time).

  Args:
    database: The database.
    action: What was attempted.
    actor: Who attempted it.
    actor_label: Label for anonymous actors (e.g. the e-mail of a login attempt).
    request: The request (client address and user agent).
    target_type: Kind of the affected object.
    target_id: Id of the affected object.
    target_label: Name of the affected object.
    details: Extra context (never secrets).
  """
  async with database.session() as session:
    session.add(
      _event(
        action=action,
        actor=actor,
        actor_label=actor_label,
        request=request,
        target_type=target_type,
        target_id=target_id,
        target_label=target_label,
        success=False,
        details=details,
      )
    )
    await session.commit()


async def prune(session: AsyncSession, older_than_days: int) -> int:
  """Delete events older than the retention period.

  Args:
    session: The database session.
    older_than_days: Retention period.

  Returns:
    The number of deleted events.
  """
  cutoff = utcnow() - dt.timedelta(days=older_than_days)
  result = await session.execute(sa.delete(AuditEvent).where(AuditEvent.at < cutoff))
  return int(getattr(result, 'rowcount', 0) or 0)
