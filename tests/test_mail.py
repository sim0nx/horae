"""Outgoing mail: settings, the test, the queue and the notifications of room managers."""

import pathlib
from collections.abc import AsyncIterator, Callable
from typing import Any

import fastapi
import httpx2
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.permissions import BuiltinRole
from backend.dav.privileges import LEVEL_PRIVILEGES, AccessLevel
from backend.db.models import GranteeKind, MailOutbox, OutsideHours, Setting
from backend.services import collections, mail, principals
from backend.settings import Settings
from tests.conftest import act_as, make_user
from tests.dav import Dav
from tests.smtp_server import SmtpServer, self_signed
from tests.test_caldav import meeting, soon
from tests.test_rooms import ROOM, make_room

pytestmark = pytest.mark.anyio

CALENDAR = '/dav/calendars/alice/default/'
PUBLIC = 'https://horae.example.org'
RIGHT = 'right'  # the password of the fake server
WRONG = 'wrong'  # a password it refuses


@pytest.fixture
async def smtp(tmp_path: pathlib.Path) -> AsyncIterator[Callable[..., Any]]:
  """Start fake SMTP servers: `await smtp('starttls', user='u', password='p')`."""
  started: list[SmtpServer] = []

  async def start(mode: str, user: str = '', password: str = '') -> SmtpServer:
    server = SmtpServer(mode, self_signed(tmp_path), user=user, password=password)
    await server.start()
    started.append(server)
    return server

  yield start
  for server in started:
    await server.stop()


def form(server: SmtpServer, **changes: Any) -> dict[str, Any]:
  """Settings of the API for a fake server."""
  return {'enabled': True, 'host': '127.0.0.1', 'port': server.port, 'security': server.mode, 'verify': False, 'from_address': 'horae@example.org'} | changes


async def admin(app: fastapi.FastAPI, db: AsyncSession) -> None:
  """Act as an admin with an address."""
  act_as(app, await make_user(db, 'root@example.org', BuiltinRole.ADMIN))


async def test_settings_keep_the_password_secret(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession) -> None:
  await admin(app, db)
  body = {
    'enabled': True,
    'host': 'mail.example.org',
    'port': 587,
    'security': 'starttls',
    'username': 'horae',
    'password': 'secret-1',
    'from_address': 'horae@example.org',
  }
  stored = (await client.put('/api/v1/settings/mail', json=body)).json()
  assert (stored['has_password'], 'password' in stored, stored['public_url']) == (True, False, None)
  row = await db.scalar(sa.select(Setting).where(Setting.key == mail.SETTING).execution_options(populate_existing=True))
  assert row is not None
  assert 'secret-1' not in str(row.value)  # encrypted with the master key

  # leaving the password out keeps it; clearing removes it
  kept = await client.put('/api/v1/settings/mail', json={key: value for key, value in body.items() if key != 'password'})
  assert kept.json()['has_password'] is True
  assert (await client.put('/api/v1/settings/mail', json=body | {'password': None, 'clear_password': True})).json()['has_password'] is False

  # no password over an unencrypted connection, no sending without a server
  refused = await client.put('/api/v1/settings/mail', json=body | {'security': 'none'})
  assert refused.status_code == 422
  assert (await client.put('/api/v1/settings/mail', json={'enabled': True})).status_code == 422
  assert (await client.put('/api/v1/settings/mail', json=body | {'host': 'mail.example.org\r\nX: y'})).status_code == 422

  act_as(app, await make_user(db, 'user@example.org', BuiltinRole.USER))
  assert (await client.get('/api/v1/settings/mail')).status_code == 403


async def test_the_test_mail_reaches_the_admin(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession, smtp: Callable[..., Any]) -> None:
  await admin(app, db)
  plain = await smtp('none')
  answer = (await client.post('/api/v1/settings/mail/test', json=form(plain))).json()
  assert answer == {'ok': True, 'recipient': 'root@example.org', 'message': ''}
  assert [(item['To'], item['Subject'], item['Auto-Submitted']) for item in plain.messages] == [('root@example.org', 'horae: test mail', 'auto-generated')]

  secure = await smtp('starttls', user='horae', password=RIGHT)
  assert (await client.post('/api/v1/settings/mail/test', json=form(secure, username='horae', password=RIGHT))).json()['ok'] is True
  assert secure.logins == ['horae']
  wrong = (await client.post('/api/v1/settings/mail/test', json=form(secure, username='horae', password=WRONG))).json()
  assert (wrong['ok'], wrong['message'].startswith('535')) == (False, True)
  # the certificate of the test server is its own: checked, it is refused
  checked = (await client.post('/api/v1/settings/mail/test', json=form(secure, username='horae', password=RIGHT, verify=True))).json()
  assert checked['ok'] is False
  assert 'CERTIFICATE_VERIFY_FAILED' in checked['message']

  tls = await smtp('tls')
  assert (await client.post('/api/v1/settings/mail/test', json=form(tls))).json()['ok'] is True
  assert len(tls.messages) == 1


def test_a_subject_cannot_add_headers() -> None:
  settings = mail.MailSettings(enabled=True, host='x', from_address='horae@example.org')
  built = mail.message(settings, 'a@example.org', 'Meeting\r\nBcc: victim@example.org', 'text')
  assert built['Subject'] == 'Meeting Bcc: victim@example.org'
  assert built['Bcc'] is None


async def _room_with_manager(app: fastapi.FastAPI, db: AsyncSession, settings: Settings, server: SmtpServer) -> None:
  room = await make_room(db, settings, OutsideHours.ASK)
  await make_user(db, 'carol@example.org', BuiltinRole.USER)
  carol = await principals.by_name(db, 'carol')
  assert carol is not None
  await collections.set_grant(db, room, GranteeKind.PRINCIPAL, carol, LEVEL_PRIVILEGES[AccessLevel.WRITE])
  await mail.save(
    db, app.state.secretbox, mail.MailSettings(enabled=True, host='127.0.0.1', port=server.port, security=mail.Security.NONE, from_address='horae@example.org')
  )
  await db.commit()


async def test_managers_are_told_of_a_request_outside_the_hours(
  app: fastapi.FastAPI, alice: Dav, db: AsyncSession, settings: Settings, smtp: Callable[..., Any]
) -> None:
  server = await smtp('none')
  await _room_with_manager(app, db, settings, server)
  await alice.put(f'{CALENDAR}late.ics', meeting('late', guest=ROOM, start=soon(18), end=soon(19)))
  await alice.put(f'{CALENDAR}day.ics', meeting('day', guest=ROOM, start=soon(9), end=soon(10)))  # accepted: no mail

  # without the public address there is no link: the mail waits
  assert await mail.send_due(app.state.database, settings, app.state.secretbox) == 0
  row = await db.scalar(sa.select(MailOutbox).execution_options(populate_existing=True))
  assert row is not None
  assert (row.recipient, row.attempts, 'public_url' in row.note) == ('carol@example.org', 1, True)

  public = settings.model_copy(update={'server': settings.server.model_copy(update={'public_url': PUBLIC})})
  await db.execute(sa.update(MailOutbox).values(next_attempt_at=sa.func.now()))
  await db.commit()
  assert await mail.send_due(app.state.database, public, app.state.secretbox) == 1
  (sent,) = server.messages
  text = sent.get_content()
  assert sent['To'] == 'carol@example.org'
  assert 'Blue room' in sent['Subject']
  assert f'{PUBLIC}/rooms/requests?request=' in text
  assert 'alice@example.org' in text
  assert await mail.send_due(app.state.database, public, app.state.secretbox) == 0  # sent once


async def test_a_request_answered_meanwhile_is_not_announced(
  app: fastapi.FastAPI, *, client: httpx2.AsyncClient, alice: Dav, db: AsyncSession, settings: Settings, smtp: Callable[..., Any]
) -> None:
  server = await smtp('none')
  await _room_with_manager(app, db, settings, server)
  await alice.put(f'{CALENDAR}late.ics', meeting('late', guest=ROOM, start=soon(18), end=soon(19)))
  carol = await make_user(db, 'erin@example.org', BuiltinRole.RESOURCE_MANAGER)
  act_as(app, carol)
  waiting = (await client.get('/api/v1/room-requests')).json()
  assert (await client.post(f'/api/v1/room-requests/{waiting[0]["id"]}/answer', json={'accept': False})).status_code == 204

  public = settings.model_copy(update={'server': settings.server.model_copy(update={'public_url': PUBLIC})})
  assert await mail.send_due(app.state.database, public, app.state.secretbox) == 0
  assert server.messages == []
  row = await db.scalar(sa.select(MailOutbox).execution_options(populate_existing=True))
  assert row is not None
  assert row.note == 'left out: no longer applies'


async def test_no_mail_while_it_is_switched_off(alice: Dav, db: AsyncSession, settings: Settings) -> None:
  await make_room(db, settings, OutsideHours.ASK)
  await alice.put(f'{CALENDAR}late.ics', meeting('late', guest=ROOM, start=soon(18), end=soon(19)))
  assert await db.scalar(sa.select(sa.func.count()).select_from(MailOutbox)) == 0
