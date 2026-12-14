"""Mail waiting to be sent."""

import datetime as dt
from typing import Any

import sqlalchemy as sa
from sqlalchemy import orm

from backend.db.base import Base, UUIDPrimaryKeyMixin, utcnow


class MailOutbox(UUIDPrimaryKeyMixin, Base):
  """A mail to send, written when it is sent (`services.mail`): a request answered meanwhile is not announced.

  Attributes:
    kind: What it is about (e.g. `room-request`).
    recipient: Address.
    payload: What the text is made from (ids, never secrets).
    created_at: When it was queued.
    next_attempt_at: When it is sent (again).
    attempts: Attempts so far.
    sent_at: When the server took it, or it was left out because it no longer applied.
    failed_at: When it was given up.
    note: The last error, or why it was left out.
  """

  __tablename__ = 'mail_outbox'
  __table_args__ = (sa.Index('ix_mail_outbox_due', 'next_attempt_at'),)

  kind: orm.Mapped[str] = orm.mapped_column(sa.String(32))
  recipient: orm.Mapped[str] = orm.mapped_column(sa.String(320))
  payload: orm.Mapped[Any] = orm.mapped_column(sa.JSON, default=dict)
  created_at: orm.Mapped[dt.datetime] = orm.mapped_column(default=utcnow)
  next_attempt_at: orm.Mapped[dt.datetime | None] = orm.mapped_column(default=utcnow)
  attempts: orm.Mapped[int] = orm.mapped_column(default=0)
  sent_at: orm.Mapped[dt.datetime | None]
  failed_at: orm.Mapped[dt.datetime | None]
  note: orm.Mapped[str] = orm.mapped_column(sa.String(500), default='')
