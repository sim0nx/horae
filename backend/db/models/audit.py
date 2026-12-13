"""Audit log."""

import datetime as dt
import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy import orm
from uuid_utils.compat import uuid7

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


class DavActivity(Base):
  """How many objects one account wrote to one collection in one hour.

  Destructive DAV operations get a row of their own in `AuditEvent`; ordinary item writes (PUT, POST, DELETE of an
  object, COPY and MOVE) only count here, so that a stolen password shows up as a flood without a row per write.
  The caller holds the lock of the collection when counting, so these rows never race.

  Attributes:
    actor_id: The acting account, as `AuditEvent.actor_id`.
    collection_id: The collection written to; for MOVE, the source and the destination.
    hour: The start of the hour (UTC).
    operation: PUT, POST, DELETE, COPY or MOVE.
    count: Writes of that operation in that hour.
  """

  __tablename__ = 'dav_activity'
  __table_args__ = (sa.Index('ix_dav_activity_collection_hour', 'collection_id', 'hour'),)

  actor_id: orm.Mapped[uuid.UUID] = orm.mapped_column(primary_key=True, default=uuid7)  # always given; the default keeps the uuid7 invariant of test_db.py
  collection_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('collection.id', ondelete='CASCADE'), primary_key=True)
  hour: orm.Mapped[dt.datetime] = orm.mapped_column(primary_key=True)
  operation: orm.Mapped[str] = orm.mapped_column(sa.String(8), primary_key=True)
  count: orm.Mapped[int] = orm.mapped_column(default=1)
