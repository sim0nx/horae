"""Async engine and session handling (SQLite via aiosqlite, PostgreSQL via psycopg)."""

import importlib.util
import logging
import os
import pathlib
from collections.abc import AsyncIterator
from typing import Annotated, Any, cast

import fastapi
import sqlalchemy as sa
import sqlalchemy.event
from sqlalchemy.ext import asyncio as sa_asyncio

logger = logging.getLogger(__name__)

SQLITE_BUSY_TIMEOUT_MS = 5000
# plain URLs from the settings get the async driver
ASYNC_DRIVERS = {'sqlite': 'sqlite+aiosqlite', 'postgresql': 'postgresql+psycopg'}


def async_url(url: str) -> sa.URL:
  """The URL with the async driver of its database (`sqlite://` -> `sqlite+aiosqlite://`).

  Args:
    url: SQLAlchemy database URL, with or without a driver.

  Returns:
    The URL with an async driver.

  Raises:
    ValueError: If the URL names a driver that is not async or a database that is not supported.
  """
  parsed = sa.make_url(url)
  backend = parsed.get_backend_name()
  if backend not in ASYNC_DRIVERS:
    raise ValueError(f'unsupported database {backend!r}; use sqlite or postgresql')
  wanted = ASYNC_DRIVERS[backend]
  if parsed.drivername not in {backend, wanted}:
    raise ValueError(f'unsupported driver {parsed.drivername!r}; use {backend}:// (horae picks {wanted})')
  return parsed.set(drivername=wanted)


def _sqlite_pragmas(dbapi_connection: Any, _record: object) -> None:  # aiosqlite's DBAPI adapter is untyped
  cursor = dbapi_connection.cursor()
  try:
    cursor.execute('PRAGMA journal_mode=WAL')
    cursor.execute('PRAGMA foreign_keys=ON')
    cursor.execute(f'PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}')
    cursor.execute('PRAGMA synchronous=NORMAL')
  finally:
    cursor.close()


def create_engine(url: str) -> sa_asyncio.AsyncEngine:
  """Create an async engine; SQLite gets WAL, enforced foreign keys and a busy timeout.

  Args:
    url: SQLAlchemy database URL (the async driver is chosen automatically).

  Returns:
    The engine.

  Raises:
    RuntimeError: If the PostgreSQL driver is not installed.
  """
  parsed = async_url(url)
  is_sqlite = parsed.get_backend_name() == 'sqlite'
  if not is_sqlite and importlib.util.find_spec('psycopg') is None:
    raise RuntimeError('PostgreSQL needs its driver: install horae with the extra "postgresql" (uv sync --extra postgresql)')
  engine = sa_asyncio.create_async_engine(parsed, pool_pre_ping=not is_sqlite)
  if is_sqlite:
    _protect_sqlite_file(parsed.database)
    sqlalchemy.event.listen(engine.sync_engine, 'connect', _sqlite_pragmas)
  return engine


def _protect_sqlite_file(database: str | None) -> None:
  """Create the SQLite file owner-only (0600) before SQLite does; its -wal/-shm files inherit that mode.

  The database holds password hashes and encrypted secrets, so it must not depend on the process umask.
  An existing file that is readable by group or others is reported, not silently changed.

  Args:
    database: The database path from the URL (None, `:memory:` and `file:` URIs are left alone).
  """
  if database is None or not database or database == ':memory:' or database.startswith('file:'):
    return
  path = pathlib.Path(database)
  if not path.exists():
    path.parent.mkdir(parents=True, exist_ok=True)
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
  elif path.stat().st_mode & 0o077:
    logger.warning('database file %s is accessible by group or others; run: chmod 600 %s', path, path)


class Database:
  """Async engine plus session factory of the application; connects lazily.

  Args:
    url: SQLAlchemy database URL (the async driver is chosen automatically).
  """

  def __init__(self, url: str) -> None:
    self.engine = create_engine(url)
    self.sessionmaker = sa_asyncio.async_sessionmaker(self.engine, expire_on_commit=False)

  def session(self) -> sa_asyncio.AsyncSession:
    """Open a new session (use as an async context manager).

    Returns:
      A new session.
    """
    return self.sessionmaker()

  async def dispose(self) -> None:
    """Close all pooled connections."""
    await self.engine.dispose()


async def get_session(request: fastapi.Request) -> AsyncIterator[sa_asyncio.AsyncSession]:
  """FastAPI dependency: one session per request, committed on success and rolled back on error.

  Args:
    request: The current request.

  Yields:
    The request's session.
  """
  database = cast('Database', request.app.state.database)
  async with database.session() as session:
    try:
      yield session
      await session.commit()
    except BaseException:
      await session.rollback()
      raise


# scope='function': commit/rollback happen before the response is sent, so a failed commit is never reported as success
DbSession = Annotated[sa_asyncio.AsyncSession, fastapi.Depends(get_session, scope='function')]
