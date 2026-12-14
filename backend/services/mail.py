"""Outgoing mail: settings (edited in the web interface), a queue in the database, sending with the standard library.

Mail is written when it is sent, from what the queue row names (`COMPOSERS`), so that a notification about something
settled meanwhile is left out. Links in mail come only from `server.public_url`, never from a request's Host header.
"""

import asyncio
import dataclasses
import datetime as dt
import email.message
import email.utils
import enum
import logging
import smtplib
import ssl
from collections.abc import Awaitable, Callable
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.db.base import utcnow
from backend.db.engine import Database
from backend.db.models import MailOutbox, Setting
from backend.security.secretbox import DecryptionError, SecretBox
from backend.settings import Settings

logger = logging.getLogger(__name__)

SETTING = 'mail'
_PASSWORD_CONTEXT = 'setting:mail:password'  # noqa: S105  # the associated data of the encryption, not a password
TIMEOUT = 20.0
BATCH = 20
# growing delays between attempts; after the last one the mail is given up
RETRY_DELAYS = (dt.timedelta(minutes=1), dt.timedelta(minutes=5), dt.timedelta(minutes=15), dt.timedelta(hours=1), dt.timedelta(hours=4))
GIVE_UP_AFTER = dt.timedelta(days=1)
POLL_SECONDS = 15.0


class Security(enum.StrEnum):
  """How the connection to the mail server is protected.

  Attributes:
    STARTTLS: Plain connection upgraded with STARTTLS (usually port 587).
    TLS: TLS from the start (usually port 465).
    NONE: No encryption; credentials are never sent over it.
  """

  STARTTLS = 'starttls'
  TLS = 'tls'
  NONE = 'none'


@dataclasses.dataclass(frozen=True, slots=True)
class MailSettings:
  """What is needed to send mail.

  Attributes:
    enabled: Mail is sent at all.
    host: The mail server.
    port: Its port.
    security: How the connection is protected.
    verify: Check the server's certificate.
    username: For authentication; empty without.
    password: For authentication; None without.
    from_address: Sender address.
    from_name: Sender display name.
  """

  enabled: bool = False
  host: str = ''
  port: int = 587
  security: Security = Security.STARTTLS
  verify: bool = True
  username: str = ''
  password: str | None = None
  from_address: str = ''
  from_name: str = 'horae'


class MailError(Exception):
  """Mail could not be handed to the server."""


async def load(session: AsyncSession, secretbox: SecretBox) -> MailSettings:
  """The stored settings, with the password decrypted.

  Args:
    session: The database session.
    secretbox: The master key.

  Returns:
    The settings; defaults (disabled) if none are stored.
  """
  row = await session.get(Setting, SETTING)
  value: dict[str, Any] = dict(row.value) if row is not None and isinstance(row.value, dict) else {}
  token = value.pop('password', None)
  password = None
  if isinstance(token, str):
    try:
      password = secretbox.decrypt(token, context=_PASSWORD_CONTEXT).decode()
    except DecryptionError:
      logger.warning('the stored mail password cannot be decrypted (another master key?)')
  fields = {field.name for field in dataclasses.fields(MailSettings)}
  return MailSettings(**{name: item for name, item in value.items() if name in fields}, password=password)


async def save(session: AsyncSession, secretbox: SecretBox, settings: MailSettings) -> None:
  """Store the settings; the password encrypted with the master key.

  Args:
    session: The database session.
    secretbox: The master key.
    settings: The settings.

  Raises:
    MailError: If a password would go over an unencrypted connection.
  """
  check(settings)
  value = {field.name: getattr(settings, field.name) for field in dataclasses.fields(MailSettings) if field.name != 'password'}
  value['security'] = settings.security.value
  if settings.password is not None:
    value['password'] = secretbox.encrypt(settings.password.encode(), context=_PASSWORD_CONTEXT)
  row = await session.get(Setting, SETTING)
  if row is None:
    session.add(Setting(key=SETTING, value=value))
  else:
    row.value = value
  await session.flush()


def check(settings: MailSettings) -> None:
  """Refuse settings that cannot work or would expose the password.

  Args:
    settings: The settings.

  Raises:
    MailError: With the reason.
  """
  if settings.security == Security.NONE and (settings.username or settings.password is not None):
    raise MailError('a user name and password are only sent over an encrypted connection')
  if settings.enabled and not (settings.host and settings.from_address):
    raise MailError('sending mail needs a server and a sender address')


def message(settings: MailSettings, recipient: str, subject: str, body: str) -> email.message.EmailMessage:
  """A plain text mail.

  Args:
    settings: Sender.
    recipient: Address.
    subject: Subject; line breaks are removed (they would start new headers).
    body: Text.

  Returns:
    The message.
  """
  mail = email.message.EmailMessage()
  mail['From'] = email.utils.formataddr((settings.from_name, settings.from_address))
  mail['To'] = recipient
  mail['Subject'] = ' '.join(subject.split())[:200]
  mail['Date'] = email.utils.format_datetime(utcnow())
  mail['Message-ID'] = email.utils.make_msgid(domain=settings.from_address.rpartition('@')[2] or None)
  mail['Auto-Submitted'] = 'auto-generated'  # RFC 3834: no automatic replies to it
  mail.set_content(body)
  return mail


def _context(settings: MailSettings) -> ssl.SSLContext:
  context = ssl.create_default_context()
  if not settings.verify:
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
  return context


def send_now(settings: MailSettings, mail: email.message.EmailMessage, *, timeout: float = TIMEOUT) -> None:
  """Hand a mail to the server (blocking; run it in a thread).

  Args:
    settings: The settings.
    mail: The message.
    timeout: Seconds for each network operation.

  Raises:
    MailError: With what the server or the connection said.
  """
  check(settings)
  try:
    if settings.security == Security.TLS:
      client: smtplib.SMTP = smtplib.SMTP_SSL(settings.host, settings.port, timeout=timeout, context=_context(settings))
    else:
      client = smtplib.SMTP(settings.host, settings.port, timeout=timeout)
    with client:
      if settings.security == Security.STARTTLS:
        client.starttls(context=_context(settings))
      if settings.username and settings.password is not None:
        client.login(settings.username, settings.password)
      client.send_message(mail)
  except smtplib.SMTPResponseException as exc:
    said = exc.smtp_error.decode(errors='replace') if isinstance(exc.smtp_error, bytes) else str(exc.smtp_error)
    raise MailError(f'{exc.smtp_code} {said[:300]}') from exc
  except (smtplib.SMTPException, OSError) as exc:
    raise MailError(f'{type(exc).__name__}: {str(exc)[:300]}') from exc


async def send(settings: MailSettings, mail: email.message.EmailMessage) -> None:
  """Hand a mail to the server without blocking the worker.

  Args:
    settings: The settings.
    mail: The message.
  """
  await asyncio.to_thread(send_now, settings, mail)


async def enqueue(session: AsyncSession, kind: str, recipient: str, payload: dict[str, Any]) -> None:
  """Queue a mail; it is written and sent by `send_due`, after the transaction commits.

  Args:
    session: The caller's session.
    kind: Key of `COMPOSERS`.
    recipient: Address.
    payload: What the text is made from.
  """
  session.add(MailOutbox(kind=kind, recipient=recipient, payload=payload, next_attempt_at=utcnow()))


async def is_enabled(session: AsyncSession) -> bool:
  """Whether mail is switched on (without decrypting anything).

  Args:
    session: The database session.

  Returns:
    True if it is.
  """
  row = await session.get(Setting, SETTING)
  return row is not None and isinstance(row.value, dict) and bool(row.value.get('enabled'))


# kind -> (session, settings, payload) -> (subject, body), or None if it no longer applies
Composer = Callable[[AsyncSession, Settings, dict[str, Any]], Awaitable[tuple[str, str] | None]]
COMPOSERS: dict[str, Composer] = {}


def _later(attempts: int, created_at: dt.datetime, now: dt.datetime) -> dt.datetime | None:
  if attempts > len(RETRY_DELAYS) or now - created_at > GIVE_UP_AFTER:
    return None
  return now + RETRY_DELAYS[min(attempts, len(RETRY_DELAYS)) - 1]


async def send_due(database: Database, settings: Settings, secretbox: SecretBox) -> int:
  """Send the mail that is due, a batch at a time.

  Rows are claimed with `FOR UPDATE SKIP LOCKED` on PostgreSQL, so that the workers share the queue; SQLite runs one
  writer at a time anyway.

  Args:
    database: The database.
    settings: The application settings (`server.public_url` for links).
    secretbox: The master key.

  Returns:
    How many were handed to the server.
  """
  sent = 0
  async with database.session() as session:
    mail_settings = await load(session, secretbox)
    if not mail_settings.enabled:
      return 0
    now = utcnow()
    query = sa.select(MailOutbox).where(MailOutbox.next_attempt_at <= now).order_by(MailOutbox.next_attempt_at).limit(BATCH)
    if session.get_bind().dialect.name == 'postgresql':
      query = query.with_for_update(skip_locked=True)
    for row in (await session.scalars(query)).all():
      composer = COMPOSERS.get(row.kind)
      row.attempts += 1
      try:
        text = await composer(session, settings, dict(row.payload)) if composer is not None else None
        if text is None:
          row.sent_at, row.next_attempt_at, row.note = now, None, 'left out: no longer applies'
          continue
        await send(mail_settings, message(mail_settings, row.recipient, *text))
      except MailError as exc:
        row.note = str(exc)[:500]
        row.next_attempt_at = _later(row.attempts, row.created_at, now)
        if row.next_attempt_at is None:
          row.failed_at = now
          logger.warning('mail to %s given up: %s', row.recipient, row.note)
        continue
      row.sent_at, row.next_attempt_at, row.note = now, None, ''
      sent += 1
    await session.commit()
  return sent


async def run_sender(database: Database, settings: Settings, secretbox: SecretBox, *, interval: float = POLL_SECONDS) -> None:
  """Send queued mail for as long as the worker runs.

  Args:
    database: The database.
    settings: The application settings.
    secretbox: The master key.
    interval: Seconds between looks at the queue.
  """
  while True:
    try:
      await send_due(database, settings, secretbox)
    except Exception:
      logger.exception('sending mail failed')  # the next round tries again
    await asyncio.sleep(interval)


async def prune(session: AsyncSession, older_than_days: int) -> int:
  """Forget mail sent or given up long ago.

  Args:
    session: The database session (the caller commits).
    older_than_days: How long it is kept.

  Returns:
    Rows removed.
  """
  cutoff = utcnow() - dt.timedelta(days=older_than_days)
  result = await session.execute(sa.delete(MailOutbox).where(sa.or_(MailOutbox.sent_at < cutoff, MailOutbox.failed_at < cutoff)))
  return int(getattr(result, 'rowcount', 0) or 0)
