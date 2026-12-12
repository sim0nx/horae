"""Alembic environment; the database URL comes from horae's settings (or `config.attributes['url']` in tests)."""

import asyncio
import concurrent.futures
import logging.config

import sqlalchemy as sa

from alembic import context
from backend.db import models  # noqa: F401  # registers all tables on Base.metadata
from backend.db.base import Base
from backend.db.engine import async_url, create_engine
from backend.settings import get_settings

config = context.config
if config.config_file_name is not None and config.attributes.get('configure_logger', True):
  logging.config.fileConfig(config.config_file_name, disable_existing_loggers=False)
target_metadata = Base.metadata


def _url() -> str:
  return config.attributes.get('url') or get_settings().database.url


def run_migrations_offline() -> None:
  """Emit SQL to stdout instead of connecting."""
  context.configure(url=async_url(_url()), target_metadata=target_metadata, literal_binds=True, render_as_batch=True)
  with context.begin_transaction():
    context.run_migrations()


def _run_migrations(connection: sa.Connection) -> None:
  # batch mode lets ALTER TABLE work on SQLite (table copy)
  context.configure(connection=connection, target_metadata=target_metadata, render_as_batch=True, compare_type=True)
  with context.begin_transaction():
    context.run_migrations()


async def run_migrations_online() -> None:
  """Run migrations against the database.

  Raises:
    RuntimeError: If a SQLite migration left rows with broken foreign keys.
  """
  engine = create_engine(_url())
  sqlite = engine.dialect.name == 'sqlite'
  try:
    async with engine.connect() as connection:
      if sqlite:
        # Batch mode rebuilds a table to alter it (copy, drop, rename). With foreign keys enforced, dropping the old
        # table would cascade-delete every row that references it, so enforcement is off while migrating (it must be
        # switched outside a transaction) and the result is checked below.
        await connection.exec_driver_sql('PRAGMA foreign_keys=OFF')
        await connection.commit()
      await connection.run_sync(_run_migrations)
      if sqlite:
        violations = (await connection.exec_driver_sql('PRAGMA foreign_key_check')).all()
        await connection.exec_driver_sql('PRAGMA foreign_keys=ON')
        await connection.commit()
        if violations:
          raise RuntimeError(f'migration left {len(violations)} rows with broken foreign keys, e.g. {violations[:3]}')
  finally:
    await engine.dispose()


def _run_online() -> None:
  try:
    asyncio.get_running_loop()
  except RuntimeError:  # the usual case: the `alembic` command or scripts/serve.sh
    asyncio.run(run_migrations_online())
    return
  # called from async code (e.g. a test): its loop cannot be blocked on, so the migration gets a loop of its own
  with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
    executor.submit(asyncio.run, run_migrations_online()).result()


if context.is_offline_mode():
  run_migrations_offline()
else:
  _run_online()
