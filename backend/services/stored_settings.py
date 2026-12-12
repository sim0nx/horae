"""Settings kept in the `setting` table as JSON objects (edited through the admin API)."""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.models import Setting
from backend.services import settings_cache


async def load(session: AsyncSession, key: str) -> dict[str, Any]:
  """The stored object.

  Args:
    session: The database session.
    key: Setting key.

  Returns:
    The object, empty if not stored yet.
  """
  row = await session.get(Setting, key)
  return dict(row.value) if row is not None and isinstance(row.value, dict) else {}


async def store(session: AsyncSession, key: str, value: dict[str, Any]) -> None:
  """Store an object (in the caller's transaction); on PostgreSQL the workers are notified when it commits.

  After the commit, API handlers call `SettingsCache.changed()` (reloads that worker; stamp file on other databases).

  Args:
    session: The database session.
    key: Setting key.
    value: The object (JSON-serialisable).
  """
  row = await session.get(Setting, key)
  if row is None:
    session.add(Setting(key=key, value=value))
  else:
    row.value = value
  await session.flush()
  await settings_cache.notify(session, key)
