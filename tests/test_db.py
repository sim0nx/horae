"""Tests for the database layer: async drivers, SQLite pragmas and file mode, UTC timestamps, migrations."""

import datetime as dt
import pathlib
import stat
import typing
import uuid

import pytest
import sqlalchemy as sa
import sqlalchemy.exc
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import orm
from uuid_utils.compat import uuid7

from backend.db import models  # noqa: F401  # registers all tables
from backend.db.base import Base, UTCDateTime
from backend.db.engine import Database, async_url
from tests.conftest import downgrade, migrate

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
  ('url', 'expected'),
  [
    ('sqlite:////abs/x.db', 'sqlite+aiosqlite:////abs/x.db'),
    ('sqlite+aiosqlite:////abs/x.db', 'sqlite+aiosqlite:////abs/x.db'),
    ('postgresql://u:p@h/db', 'postgresql+psycopg://u:***@h/db'),
    ('postgresql+psycopg://u@h/db', 'postgresql+psycopg://u@h/db'),
  ],
)
def test_async_driver_is_chosen(url: str, expected: str) -> None:
  assert str(async_url(url)) == expected


@pytest.mark.parametrize('url', ['postgresql+psycopg2://u@h/db', 'sqlite+pysqlite:///x.db', 'mysql://u@h/db'])
def test_other_drivers_are_refused(url: str) -> None:
  with pytest.raises(ValueError, match='unsupported'):
    async_url(url)


async def test_sqlite_pragmas_and_private_file(tmp_path: pathlib.Path) -> None:
  path = tmp_path / 'sub' / 'horae.db'
  database = Database(f'sqlite:///{path}')
  async with database.engine.connect() as connection:
    assert (await connection.exec_driver_sql('PRAGMA journal_mode')).scalar() == 'wal'
    assert (await connection.exec_driver_sql('PRAGMA foreign_keys')).scalar() == 1
    assert (await connection.exec_driver_sql('PRAGMA busy_timeout')).scalar() == 5000
  await database.dispose()

  assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_existing_world_readable_sqlite_file_is_reported(tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture) -> None:
  path = tmp_path / 'horae.db'
  path.touch(mode=0o644)
  path.chmod(0o644)

  Database(f'sqlite:///{path}')

  assert 'accessible by group or others' in caplog.text
  assert stat.S_IMODE(path.stat().st_mode) == 0o644  # reported, not changed


def _schema_diff(connection: sa.Connection) -> list[typing.Any]:
  return compare_metadata(MigrationContext.configure(connection, opts={'compare_type': True}), Base.metadata)


def _tables(connection: sa.Connection) -> set[str]:
  return set(sa.inspect(connection).get_table_names())


async def test_migrations_match_models_and_downgrade_cleanly(db_url: str) -> None:
  migrate(db_url)
  database = Database(db_url)
  async with database.engine.connect() as connection:
    assert await connection.run_sync(_schema_diff) == [], 'models and migrations differ: run `alembic revision --autogenerate`'

  downgrade(db_url)
  async with database.engine.connect() as connection:
    assert await connection.run_sync(_tables) == {'alembic_version'}
  await database.dispose()


class _Probe(Base):
  __tablename__ = 'probe_only_in_tests'
  id: orm.Mapped[uuid.UUID] = orm.mapped_column(primary_key=True, default=uuid7)
  at: orm.Mapped[dt.datetime]


Base.metadata.remove(typing.cast('sa.Table', _Probe.__table__))  # not part of the schema the migrations are checked against


async def test_utc_datetime_roundtrip_and_naive_rejection(db_url: str) -> None:
  database = Database(db_url)
  table = typing.cast('sa.Table', _Probe.__table__)
  async with database.engine.begin() as connection:
    await connection.run_sync(table.metadata.create_all, tables=[table])
  try:
    aware = dt.datetime(2026, 12, 4, 12, 0, tzinfo=dt.timezone(dt.timedelta(hours=1)))
    async with database.session() as session:
      probe = _Probe(at=aware)
      session.add(probe)
      await session.commit()
    async with database.session() as session:
      loaded = await session.get(_Probe, probe.id)
      assert loaded is not None
      assert loaded.at == aware
      assert loaded.at.tzinfo == dt.UTC

    async with database.session() as session:
      session.add(_Probe(at=dt.datetime(2026, 1, 1)))  # noqa: DTZ001  # the point of the test
      with pytest.raises(sqlalchemy.exc.StatementError, match='naive datetime'):
        await session.commit()
  finally:
    async with database.engine.begin() as connection:
      await connection.run_sync(table.metadata.drop_all, tables=[table])
    await database.dispose()


def test_type_annotation_map_uses_custom_types() -> None:
  assert isinstance(_Probe.__table__.c.at.type, UTCDateTime)
  assert isinstance(_Probe.__table__.c.id.type, sa.Uuid)


def test_uuid_primary_keys_default_to_uuid7() -> None:
  for table in Base.metadata.tables.values():
    for column in table.primary_key.columns:
      if isinstance(column.type, sa.Uuid) and not column.foreign_keys:  # FK keys take the referenced id
        assert column.default is not None, column
        assert column.default.arg(None).version == 7, column
