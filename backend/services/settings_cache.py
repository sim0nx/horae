"""Settings stored in the database, kept in memory by every worker and reloaded when they change.

- PostgreSQL: saving a setting sends `NOTIFY horae_settings` in the same transaction (delivered on commit); each
  worker holds one `LISTEN` connection and reloads on every notification. A lost connection forces a reload on the
  next read and is re-established with backoff.
- Other databases (SQLite): `changed()` touches a stamp file under `storage.path` after the commit; workers compare
  its identity (inode, mtime) at most every `database.settings_check_seconds` and reload when it differs.

The worker that saves reloads at once in both cases.
"""

import asyncio
import contextlib
import logging
import pathlib
import time
import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.engine import Database
from backend.db.models import Setting

logger = logging.getLogger(__name__)

CHANNEL = 'horae_settings'
MAX_BACKOFF_SECONDS = 60.0


def is_postgresql(database: Database) -> bool:
  """Whether the database is PostgreSQL (LISTEN/NOTIFY available).

  Args:
    database: The database.

  Returns:
    True for PostgreSQL.
  """
  return database.engine.dialect.name == 'postgresql'


async def notify(session: AsyncSession, key: str) -> None:
  """Announce a change of `key` to every worker when the transaction commits (PostgreSQL only; no-op otherwise).

  Args:
    session: The session that changes the setting.
    key: The setting key.
  """
  if session.get_bind().dialect.name == 'postgresql':
    await session.execute(sa.select(sa.func.pg_notify(CHANNEL, key)))


class SettingsCache:
  """All rows of the `setting` table, per worker.

  Args:
    database: The application database.
    stamp_path: Stamp file (non-PostgreSQL databases).
    check_seconds: Minimum time between stamp checks.
  """

  def __init__(self, database: Database, stamp_path: pathlib.Path, check_seconds: int) -> None:
    self._database = database
    self._stamp_path = stamp_path
    self._check_seconds = check_seconds
    self._values: dict[str, Any] = {}
    self._loaded = False
    self._stamp: tuple[int, int] | None = None
    self._checked_at = 0.0
    self._lock = asyncio.Lock()
    self._postgresql = is_postgresql(database)
    self._listening = False

  async def get(self, key: str) -> dict[str, Any]:
    """The current value of a setting.

    Args:
      key: The setting key.

    Returns:
      Its JSON object (empty if not stored).
    """
    await self._ensure_fresh()
    value = self._values.get(key)
    return dict(value) if isinstance(value, dict) else {}

  async def reload(self) -> None:
    """Read every setting from the database."""
    async with self._lock:
      stamp = self._read_stamp()
      async with self._database.session() as session:
        rows = await session.scalars(sa.select(Setting))
        self._values = {row.key: row.value for row in rows}
      self._loaded = True
      self._stamp = stamp
      self._checked_at = time.monotonic()

  async def changed(self) -> None:
    """Call after committing a change: reload here, and tell the other workers (stamp file; PostgreSQL notified on commit)."""
    if not self._postgresql:
      await asyncio.to_thread(self._touch_stamp)
    await self.reload()

  async def _ensure_fresh(self) -> None:
    if not self._loaded:
      await self.reload()
      return
    if self._postgresql and self._listening:
      return
    if self._postgresql:  # not listening (yet, or the connection was lost): read the database each time
      await self.reload()
      return
    now = time.monotonic()
    if now - self._checked_at < self._check_seconds:
      return
    self._checked_at = now
    if await asyncio.to_thread(self._read_stamp) != self._stamp:
      await self.reload()

  def _read_stamp(self) -> tuple[int, int] | None:
    try:
      stat = self._stamp_path.stat()
    except FileNotFoundError:
      return None
    return stat.st_ino, stat.st_mtime_ns

  def _touch_stamp(self) -> None:
    # a new file each time (atomic rename): the inode changes even when two saves share a timestamp
    self._stamp_path.parent.mkdir(parents=True, exist_ok=True)
    temp = self._stamp_path.with_name(f'{self._stamp_path.name}.{uuid.uuid4().hex}')
    temp.write_text(f'{time.time_ns()}\n', encoding='ascii')
    temp.replace(self._stamp_path)

  async def listen(self) -> None:
    """PostgreSQL: listen for changes until cancelled, reconnecting with backoff (no-op on other databases)."""
    if not self._postgresql:
      return
    import psycopg  # noqa: PLC0415  # PostgreSQL installations only

    url = self._database.engine.url.set(drivername='postgresql').render_as_string(hide_password=False)
    backoff = 1.0
    while True:
      try:
        async with await psycopg.AsyncConnection.connect(url, autocommit=True) as connection:
          await connection.execute(f'LISTEN {CHANNEL}')
          self._listening = True
          await self.reload()  # changes made while not listening
          backoff = 1.0
          async for _notification in connection.notifies():
            await self.reload()
      except asyncio.CancelledError:
        raise
      except Exception as exc:  # noqa: BLE001  # any failure: fall back to reading the database, retry later
        logger.warning('settings listener lost its connection (%s); reconnecting in %.0f s', exc, backoff)
      finally:
        self._listening = False
        self._loaded = False  # force a reload on the next read
      await asyncio.sleep(backoff)
      backoff = min(backoff * 2, MAX_BACKOFF_SECONDS)


async def run_listener(cache: SettingsCache) -> None:
  """Run the PostgreSQL listener, swallowing its cancellation (lifespan task).

  Args:
    cache: The cache.
  """
  with contextlib.suppress(asyncio.CancelledError):
    await cache.listen()
