"""Admin settings of outgoing mail, with a test that sends to the admin."""

from typing import Annotated

import fastapi
import pydantic

from backend.api import state as app_state
from backend.api.problems import Problem
from backend.api.v1.schemas import Email, Strict
from backend.auth import throttle
from backend.auth.confirmation import ConfirmedPrincipal
from backend.auth.permissions import GlobalPermission
from backend.auth.principal import Principal, require
from backend.db.engine import DbSession
from backend.services import mail

router = fastapi.APIRouter(prefix='/settings', tags=['settings'])

Admin = Annotated[Principal, fastapi.Depends(require(GlobalPermission.ADMIN))]
HOST = r'^[A-Za-z0-9.\-]{1,253}$|^\[?[0-9A-Fa-f:.]{2,45}\]?$'


class MailSettingsOut(pydantic.BaseModel):
  """Outgoing mail as configured; the password is never returned.

  Attributes:
    enabled: Mail is sent.
    host: The mail server.
    port: Its port.
    security: `starttls`, `tls` or `none`.
    verify: The server's certificate is checked.
    username: For authentication; empty without.
    has_password: A password is stored.
    from_address: Sender address.
    from_name: Sender display name.
    public_url: `server.public_url`, the base of every link in mail; without it no notification is sent.
  """

  enabled: bool
  host: str
  port: int
  security: mail.Security
  verify: bool
  username: str
  has_password: bool
  from_address: str
  from_name: str
  public_url: str | None

  @classmethod
  def of(cls, settings: mail.MailSettings, public_url: str | None) -> 'MailSettingsOut':
    """Build from the stored settings.

    Args:
      settings: The settings.
      public_url: The configured public URL.

    Returns:
      The API representation.
    """
    return cls(
      enabled=settings.enabled,
      host=settings.host,
      port=settings.port,
      security=settings.security,
      verify=settings.verify,
      username=settings.username,
      has_password=settings.password is not None,
      from_address=settings.from_address,
      from_name=settings.from_name,
      public_url=public_url,
    )


class MailSettingsIn(Strict):
  """Outgoing mail.

  Attributes:
    enabled: Send mail.
    host: The mail server (a name or an address).
    port: Its port.
    security: `starttls` (port 587), `tls` (port 465) or `none` (no password over it).
    verify: Check the server's certificate (switch off only for a server you trust with a certificate of its own).
    username: For authentication; empty without.
    password: A new password; omitted keeps the stored one.
    clear_password: Remove the stored password.
    from_address: Sender address.
    from_name: Sender display name.
  """

  enabled: bool = False
  host: str = pydantic.Field(default='', pattern=HOST + r'|^$')
  port: int = pydantic.Field(default=587, ge=1, le=65535)
  security: mail.Security = mail.Security.STARTTLS
  verify: bool = True
  username: str = pydantic.Field(default='', max_length=320)
  password: str | None = pydantic.Field(default=None, max_length=1024)
  clear_password: bool = False
  from_address: Email | None = None
  from_name: str = pydantic.Field(default='horae', max_length=100, pattern=r'^[^\r\n]*$')

  def settings(self, stored: mail.MailSettings) -> mail.MailSettings:
    """The settings these values make, keeping the stored password unless it is replaced or cleared.

    Args:
      stored: What is stored now.

    Returns:
      The settings.
    """
    password = None if self.clear_password else self.password if self.password is not None else stored.password
    return mail.MailSettings(
      enabled=self.enabled,
      host=self.host,
      port=self.port,
      security=self.security,
      verify=self.verify,
      username=self.username,
      password=password,
      from_address=self.from_address or '',
      from_name=self.from_name,
    )


class MailTestResult(pydantic.BaseModel):
  """What the mail server answered.

  Attributes:
    ok: The server took the test mail.
    recipient: Where it went.
    message: The server's error, if any.
  """

  ok: bool
  recipient: str
  message: str


@router.get('/mail')
async def get_mail_settings(request: fastapi.Request, session: DbSession, _admin: Admin) -> MailSettingsOut:
  """The settings of outgoing mail.

  Args:
    request: The current request.
    session: The database session.
    _admin: An admin.

  Returns:
    The settings, without the password.
  """
  stored = await mail.load(session, app_state.secretbox(request))
  return MailSettingsOut.of(stored, app_state.settings(request).server.public_url)


@router.put('/mail')
async def set_mail_settings(
  body: MailSettingsIn, request: fastapi.Request, session: DbSession, _admin: Admin, _confirmed: ConfirmedPrincipal
) -> MailSettingsOut:
  """Change the settings of outgoing mail; they decide where mail with links goes, so they need a fresh confirmation.

  Args:
    body: The settings.
    request: The current request.
    session: The database session.
    _admin: An admin.
    _confirmed: The session was confirmed a moment ago.

  Returns:
    The settings, without the password.

  Raises:
    Problem: 422 for settings that cannot work or would expose the password.
  """
  box = app_state.secretbox(request)
  wanted = body.settings(await mail.load(session, box))
  try:
    await mail.save(session, box, wanted)
  except mail.MailError as exc:
    raise Problem(422, 'Validation failed', str(exc)) from exc
  request.state.audit_details = {
    'enabled': wanted.enabled,
    'host': wanted.host,
    'security': wanted.security.value,
    'password_changed': body.password is not None or body.clear_password,
  }
  return MailSettingsOut.of(wanted, app_state.settings(request).server.public_url)


@router.post('/mail/test')
async def test_mail_settings(body: MailSettingsIn, request: fastapi.Request, session: DbSession, admin: Admin) -> MailTestResult:
  """Send a test mail to the admin with the values of the form (the stored password unless another is given).

  Args:
    body: The settings to try.
    request: The current request.
    session: The database session.
    admin: An admin.

  Returns:
    Whether the server took it, and what it said.

  Raises:
    Problem: 422 without an own address or for settings that cannot work, 429 after too many tests.
  """
  if admin.label is None or '@' not in admin.label:
    raise Problem(422, 'Validation failed', 'your account has no e-mail address to send the test to')
  # failed tests are counted, as attempts to sign in are: the server's answers must not be a probe for passwords
  keys = [f'mailtest:{admin.id}']
  wait = await throttle.reserve(app_state.database(request), keys, app_state.settings(request).login)
  if wait is not None:
    raise Problem(429, 'Too many attempts', f'retry in {wait} seconds', retry_after=wait)
  wanted = body.settings(await mail.load(session, app_state.secretbox(request)))
  try:
    mail.check(wanted)
  except mail.MailError as exc:
    raise Problem(422, 'Validation failed', str(exc)) from exc
  text = 'This is a test of the mail settings of horae. If you can read it, notifications will reach people.\n'
  try:
    await mail.send(wanted, mail.message(wanted, admin.label, 'horae: test mail', text))
  except mail.MailError as exc:
    return MailTestResult(ok=False, recipient=admin.label, message=str(exc))
  await throttle.succeeded(session, keys)
  return MailTestResult(ok=True, recipient=admin.label, message='')
