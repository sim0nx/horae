"""Brute-force protection: progressive delays per account, per IP and per MFA user; never a permanent lockout.

Password and second-factor attempts are *reserved* before they run: `reserve` counts the attempt in its own,
serialised transaction, so parallel requests see each other and cannot all slip past the check; a successful attempt
then calls `succeeded`, which forgets the account/MFA failures and refunds the attempt on the IP key. API keys keep
check-then-record (`retry_after` + `record_failure`): their secrets are 256-bit random, so a race gains nothing, and
reserving would add two writes to every pip/uv request.

Writes in their own transaction need the caller to hold no write transaction (SQLite allows one writer at a time).
"""

import datetime as dt
import ipaddress
from collections.abc import Iterable

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.base import utcnow
from backend.db.engine import Database
from backend.db.models import LoginThrottle
from backend.settings import LoginSettings

# an IP address is shared by many users (NAT, proxies), so it gets a larger allowance than a single account
IP_ALLOWANCE_FACTOR = 4
# failures older than this no longer count
FORGET_AFTER = dt.timedelta(hours=24)


def account_key(email: str) -> str:
  """Throttle key of a login name.

  Args:
    email: The e-mail address typed at the login.

  Returns:
    The key.
  """
  return f'acct:{email.strip().lower()}'


def _network(address: str | None) -> str:
  # with IPv6 everybody has at least a /64, that is 2^64 addresses to try from: they count as one
  try:
    parsed = ipaddress.ip_address(address or '')
  except ValueError:
    return address or 'unknown'
  if isinstance(parsed, ipaddress.IPv6Address):
    return str(parsed.ipv4_mapped or ipaddress.ip_network((parsed, 64), strict=False))
  return str(parsed)


def ip_key(address: str | None) -> str:
  """Throttle key of a client address.

  Args:
    address: The client address.

  Returns:
    The key.
  """
  return f'ip:{_network(address)}'


def key_ip_key(address: str | None) -> str:
  """Throttle key of a client address for API keys, counted apart from passwords.

  A device with an old key tries for ever; that must not delay the people who sign in from the same address.

  Args:
    address: The client address.

  Returns:
    The key.
  """
  return f'ip:key:{_network(address)}'


def freebusy_key(address: str | None) -> str:
  """Throttle key of the public free/busy address, counted apart from sign-ins.

  Args:
    address: The client address.

  Returns:
    The key.
  """
  return f'ip:freebusy:{_network(address)}'


def mfa_key(user_id: object) -> str:
  """Throttle key of second-factor attempts of a user.

  Args:
    user_id: The user's id.

  Returns:
    The key.
  """
  return f'mfa:{user_id}'


def confirm_key(session_id: object) -> str:
  """Throttle key of the confirmations of one session (password, code or key before a sensitive change).

  Apart from `mfa_key`: wrong proofs from a stolen session must not lock the account out of signing in with its
  second factor, nor its owner out of confirming in another session, e.g. to change the password.

  Args:
    session_id: The id of the `UserSession`.

  Returns:
    The key.
  """
  return f'confirm:{session_id}'


def _free_failures(key: str, settings: LoginSettings) -> int:
  return settings.free_failures * (IP_ALLOWANCE_FACTOR if key.startswith('ip:') else 1)


def _delay(failures: int, key: str, settings: LoginSettings) -> dt.timedelta | None:
  excess = failures - _free_failures(key, settings)
  if excess <= 0:
    return None
  return dt.timedelta(seconds=min(2 ** (excess - 1), settings.max_delay_seconds))


async def retry_after(database: Database, keys: Iterable[str]) -> int | None:
  """Seconds until the next attempt is allowed.

  Args:
    database: The database.
    keys: Throttle keys of the attempt.

  Returns:
    The seconds to wait, or None if no key is currently delayed.
  """
  now = utcnow()
  async with database.session() as session:
    rows = (await session.scalars(sa.select(LoginThrottle).where(LoginThrottle.key.in_(list(keys))))).all()
  waits = [int((row.blocked_until - now).total_seconds()) + 1 for row in rows if row.blocked_until is not None and row.blocked_until > now]
  return max(waits) if waits else None


async def record_failure(database: Database, keys: Iterable[str], settings: LoginSettings) -> None:
  """Count a failed attempt; beyond the free allowance each failure doubles the delay (capped).

  Args:
    database: The database.
    keys: Throttle keys of the attempt.
    settings: Login settings.
  """
  now = utcnow()
  async with database.session() as session:
    for key in keys:
      row = await session.get(LoginThrottle, key)
      if row is None or now - row.last_failure_at > FORGET_AFTER:
        row = row or LoginThrottle(key=key)
        row.failures = 0
        row.blocked_until = None
        session.add(row)
      row.failures += 1
      row.last_failure_at = now
      delay = _delay(row.failures, key, settings)
      if delay is not None:
        row.blocked_until = now + delay
    await session.commit()


async def reserve(database: Database, keys: Iterable[str], settings: LoginSettings) -> int | None:
  """Count an attempt before it runs.

  The transaction starts with a write (insert-or-ignore of the rows), which takes SQLite's write lock, and reads the
  rows `FOR UPDATE` on PostgreSQL, so concurrent attempts are serialised across tasks and worker processes.

  Args:
    database: The database.
    keys: Throttle keys of the attempt.
    settings: Login settings.

  Returns:
    The seconds to wait (and nothing is counted) if a key is currently delayed, else None.
  """
  keys = list(dict.fromkeys(keys))
  now = utcnow()
  async with database.session() as session:
    insert = postgresql.insert if session.get_bind().dialect.name == 'postgresql' else sqlite.insert
    await session.execute(insert(LoginThrottle).values([{'key': key, 'failures': 0, 'last_failure_at': now} for key in keys]).on_conflict_do_nothing())
    rows = (await session.scalars(sa.select(LoginThrottle).where(LoginThrottle.key.in_(keys)).with_for_update())).all()
    waits = [int((row.blocked_until - now).total_seconds()) + 1 for row in rows if row.blocked_until is not None and row.blocked_until > now]
    if waits:
      await session.rollback()
      return max(waits)
    for row in rows:
      if now - row.last_failure_at > FORGET_AFTER:
        row.failures = 0
        row.blocked_until = None
      row.failures += 1
      row.last_failure_at = now
      delay = _delay(row.failures, row.key, settings)
      if delay is not None:
        row.blocked_until = now + delay
    await session.commit()
  return None


async def succeeded(session: AsyncSession, keys: Iterable[str]) -> None:
  """After a successful reserved attempt, in the caller's transaction: forget account/MFA failures, refund the IP attempt.

  Args:
    session: The caller's session.
    keys: Throttle keys of the attempt.
  """
  keys = list(keys)
  await reset(session, keys)
  ip_keys = [key for key in keys if key.startswith('ip:')]
  if ip_keys:
    await session.execute(
      sa.update(LoginThrottle).where(LoginThrottle.key.in_(ip_keys), LoginThrottle.failures > 0).values(failures=LoginThrottle.failures - 1)
    )


async def reset(session: AsyncSession, keys: Iterable[str]) -> None:
  """Forget failures after a successful authentication, in the caller's transaction.

  IP keys are not reset, so one valid login cannot unlock an attacking address.

  Args:
    session: The caller's session.
    keys: Throttle keys of the attempt.
  """
  await session.execute(sa.delete(LoginThrottle).where(LoginThrottle.key.in_([key for key in keys if not key.startswith('ip:')])))
