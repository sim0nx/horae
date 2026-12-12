"""Audit log viewer (`audit.read`)."""

import datetime as dt
import uuid
from typing import Annotated, Any

import fastapi
import pydantic
import sqlalchemy as sa

from backend.api.v1.schemas import Strict
from backend.auth.permissions import GlobalPermission
from backend.auth.principal import Principal, require
from backend.db.engine import DbSession
from backend.db.models import AuditEvent

router = fastapi.APIRouter(tags=['audit'])

Auditor = Annotated[Principal, fastapi.Depends(require(GlobalPermission.AUDIT_READ))]


class AuditEventOut(pydantic.BaseModel):
  """One audit event.

  Attributes:
    model_config: Built from ORM rows.
    id: Sequence number.
    at: When it happened.
    actor_type: user, service_account, system or anonymous.
    actor_id: The actor.
    actor_label: E-mail or name of the actor.
    via: session or `api_key:<id>`.
    action: What was done.
    target_type: Kind of the affected object.
    target_id: Id of the affected object.
    target_label: Name of the affected object.
    ip: Client address.
    user_agent: Client software.
    success: Whether it succeeded.
    details: Extra context.
  """

  model_config = pydantic.ConfigDict(from_attributes=True)

  id: int
  at: dt.datetime
  actor_type: str
  actor_id: uuid.UUID | None
  actor_label: str | None
  via: str | None
  action: str
  target_type: str | None
  target_id: str | None
  target_label: str | None
  ip: str | None
  user_agent: str | None
  success: bool
  details: dict[str, Any]


class AuditPage(pydantic.BaseModel):
  """A page of events, newest first.

  Attributes:
    items: The events.
    total: Number of matching events.
  """

  items: list[AuditEventOut]
  total: int


class AuditQuery(Strict):
  """Filters: `action` matches a prefix (e.g. `projects.`), `actor`/`target` match labels case-insensitively.

  Attributes:
    action: Action prefix.
    actor: Part of the actor label.
    target: Part of the target label.
    success: Only successes or failures.
    since: From this time on.
    until: Before this time.
    offset: Events to skip.
    limit: Page size.
  """

  action: Annotated[str, pydantic.StringConstraints(max_length=64)] | None = None
  actor: Annotated[str, pydantic.StringConstraints(max_length=320)] | None = None
  target: Annotated[str, pydantic.StringConstraints(max_length=320)] | None = None
  success: bool | None = None
  since: dt.datetime | None = None
  until: dt.datetime | None = None
  offset: Annotated[int, pydantic.Field(ge=0)] = 0
  limit: Annotated[int, pydantic.Field(ge=1, le=500)] = 100


@router.get('/audit')
async def list_events(session: DbSession, _auditor: Auditor, params: Annotated[AuditQuery, fastapi.Query()]) -> AuditPage:
  """Search the audit log, newest first.

  Args:
    session: The database session.
    _auditor: Requires `audit.read`.
    params: Filters and paging.

  Returns:
    A page of events.
  """
  query = sa.select(AuditEvent)
  if params.action is not None:
    query = query.where(AuditEvent.action.startswith(params.action, autoescape=True))
  if params.actor is not None:
    query = query.where(sa.func.lower(AuditEvent.actor_label).contains(params.actor.lower(), autoescape=True))
  if params.target is not None:
    query = query.where(sa.func.lower(AuditEvent.target_label).contains(params.target.lower(), autoescape=True))
  if params.success is not None:
    query = query.where(AuditEvent.success.is_(params.success))
  if params.since is not None:
    query = query.where(AuditEvent.at >= params.since)
  if params.until is not None:
    query = query.where(AuditEvent.at < params.until)
  total = await session.scalar(sa.select(sa.func.count()).select_from(query.subquery())) or 0
  rows = await session.scalars(query.order_by(AuditEvent.id.desc()).offset(params.offset).limit(params.limit))
  return AuditPage(items=[AuditEventOut.model_validate(row) for row in rows], total=total)
