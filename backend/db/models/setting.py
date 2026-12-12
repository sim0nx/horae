"""Runtime settings editable by admins (e.g. global MFA enforcement)."""

import datetime as dt
from typing import Any

import sqlalchemy as sa
from sqlalchemy import orm

from backend.db.base import Base, utcnow


class Setting(Base):
  """A key/value setting stored as JSON.

  Attributes:
    key: Setting name.
    value: JSON value.
    updated_at: Last change.
  """

  __tablename__ = 'setting'

  key: orm.Mapped[str] = orm.mapped_column(sa.String(100), primary_key=True)
  value: orm.Mapped[Any] = orm.mapped_column(sa.JSON)
  updated_at: orm.Mapped[dt.datetime] = orm.mapped_column(default=utcnow, onupdate=utcnow)
