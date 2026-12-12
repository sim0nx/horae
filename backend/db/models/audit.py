"""Audit log."""

import datetime as dt
import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy import orm

from backend.db.base import Base, utcnow


class AuditEvent(Base):
  """Who did what, when and from where. Append-only from the application; only the retention job deletes.

  Attributes:
    id: Sequence number.
    at: When it happened.
    actor_type: user, service_account, system or anonymous.
    actor_id: The actor.
    actor_label: E-mail or name of the actor (or of a failed login attempt).
    via: session, or `api_key:<id>`.
    action: What was done (e.g. `users.create_user`).
    target_type: Kind of the affected object.
    target_id: Id of the affected object.
    target_label: Name of the affected object.
    ip: Client address.
    user_agent: Client software.
    success: Whether the action succeeded.
    details: Extra context (never secrets).
  """

  __tablename__ = 'audit_event'

  id: orm.Mapped[int] = orm.mapped_column(primary_key=True, autoincrement=True)
  at: orm.Mapped[dt.datetime] = orm.mapped_column(default=utcnow, index=True)
  actor_type: orm.Mapped[str] = orm.mapped_column(sa.String(32))
  actor_id: orm.Mapped[uuid.UUID | None]
  actor_label: orm.Mapped[str | None] = orm.mapped_column(sa.String(320))
  via: orm.Mapped[str | None] = orm.mapped_column(sa.String(64))
  action: orm.Mapped[str] = orm.mapped_column(sa.String(64), index=True)
  target_type: orm.Mapped[str | None] = orm.mapped_column(sa.String(32))
  target_id: orm.Mapped[str | None] = orm.mapped_column(sa.String(64))
  target_label: orm.Mapped[str | None] = orm.mapped_column(sa.String(320))
  ip: orm.Mapped[str | None] = orm.mapped_column(sa.String(45))
  user_agent: orm.Mapped[str | None] = orm.mapped_column(sa.String(300))
  success: orm.Mapped[bool] = orm.mapped_column(default=True)
  details: orm.Mapped[Any] = orm.mapped_column(sa.JSON, default=dict)
