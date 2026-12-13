"""Authentication state: browser sessions, login throttling, second factors."""

import datetime as dt
import enum
import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy import orm

from backend.db.base import Base, UUIDPrimaryKeyMixin, enum_column, utcnow


class SessionState(enum.StrEnum):
  """Progress of a login.

  Attributes:
    MFA_PENDING: Password accepted, second factor outstanding.
    ACTIVE: Fully logged in.
  """

  MFA_PENDING = 'mfa_pending'
  ACTIVE = 'active'


class AuthMethod(enum.StrEnum):
  """How the session was established.

  Attributes:
    PASSWORD: E-mail and password (plus second factor when enrolled).
    OIDC: Single sign-on.
  """

  PASSWORD = 'password'  # noqa: S105
  OIDC = 'oidc'


class UserSession(UUIDPrimaryKeyMixin, Base):
  """A browser session; only the SHA-256 of the cookie token is stored.

  Attributes:
    token_hash: SHA-256 of the cookie token.
    user_id: The user.
    state: Login progress.
    auth_method: Password or OIDC.
    csrf_token: Token the browser must echo in the CSRF header.
    webauthn_challenge: Pending WebAuthn ceremony (registration or authentication), base64url.
    created_at: Start of the session.
    last_seen_at: Last request (written at most once a minute).
    expires_at: Absolute end of the session.
    ip: Client address at login.
    user_agent: Browser at login.
    revoked_at: When the session was ended.
    confirmed_at: When the user last proved to be at the browser (see `backend.auth.confirmation`).
  """

  __tablename__ = 'user_session'

  token_hash: orm.Mapped[str] = orm.mapped_column(sa.String(64), unique=True)
  user_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('user.id', ondelete='CASCADE'), index=True)
  state: orm.Mapped[SessionState] = orm.mapped_column(enum_column(SessionState, 'session_state'))
  auth_method: orm.Mapped[AuthMethod] = orm.mapped_column(enum_column(AuthMethod, 'auth_method'))
  csrf_token: orm.Mapped[str] = orm.mapped_column(sa.String(64))
  webauthn_challenge: orm.Mapped[str | None] = orm.mapped_column(sa.String(128))
  created_at: orm.Mapped[dt.datetime] = orm.mapped_column(default=utcnow)
  last_seen_at: orm.Mapped[dt.datetime] = orm.mapped_column(default=utcnow)
  expires_at: orm.Mapped[dt.datetime]
  ip: orm.Mapped[str | None] = orm.mapped_column(sa.String(45))
  user_agent: orm.Mapped[str | None] = orm.mapped_column(sa.String(300))
  revoked_at: orm.Mapped[dt.datetime | None]
  confirmed_at: orm.Mapped[dt.datetime | None]


class LoginThrottle(Base):
  """Failed authentication attempts per key (`acct:<email>`, `ip:<address>`, `mfa:<user id>`).

  Attributes:
    key: The throttled key.
    failures: Counted attempts.
    last_failure_at: Last counted attempt.
    blocked_until: No attempts before this time.
  """

  __tablename__ = 'login_throttle'

  key: orm.Mapped[str] = orm.mapped_column(sa.String(400), primary_key=True)
  failures: orm.Mapped[int] = orm.mapped_column(default=0)
  last_failure_at: orm.Mapped[dt.datetime] = orm.mapped_column(default=utcnow)
  blocked_until: orm.Mapped[dt.datetime | None]


class TotpCredential(Base):
  """A user's TOTP secret (encrypted with the master key); unusable until confirmed with a first code.

  Attributes:
    user_id: The user.
    secret_encrypted: The secret, encrypted with the master key.
    confirmed_at: When the first code was accepted.
    last_used_step: Time step of the last accepted code; codes for this or earlier steps are rejected (replay protection).
    created_at: When the setup started.
  """

  __tablename__ = 'totp_credential'

  user_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('user.id', ondelete='CASCADE'), primary_key=True)
  secret_encrypted: orm.Mapped[str] = orm.mapped_column(sa.Text)
  confirmed_at: orm.Mapped[dt.datetime | None]
  last_used_step: orm.Mapped[int | None]
  created_at: orm.Mapped[dt.datetime] = orm.mapped_column(default=utcnow)


class WebAuthnCredential(UUIDPrimaryKeyMixin, Base):
  """A registered security key or passkey.

  Attributes:
    user_id: The user.
    credential_id: The authenticator's credential id.
    public_key: The credential's public key (COSE).
    sign_count: Signature counter (a regression hints at a cloned key).
    transports: Transports reported by the browser.
    name: Label given by the user.
    created_at: When it was registered.
    last_used_at: Last successful use.
  """

  __tablename__ = 'webauthn_credential'

  user_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('user.id', ondelete='CASCADE'), index=True)
  credential_id: orm.Mapped[bytes] = orm.mapped_column(sa.LargeBinary(1024), unique=True)
  public_key: orm.Mapped[bytes] = orm.mapped_column(sa.LargeBinary(2048))
  sign_count: orm.Mapped[int] = orm.mapped_column(default=0)
  transports: orm.Mapped[Any] = orm.mapped_column(sa.JSON, default=list)
  name: orm.Mapped[str] = orm.mapped_column(sa.String(100))
  created_at: orm.Mapped[dt.datetime] = orm.mapped_column(default=utcnow)
  last_used_at: orm.Mapped[dt.datetime | None]


class RecoveryCode(UUIDPrimaryKeyMixin, Base):
  """A single-use recovery code (argon2id hash).

  Attributes:
    user_id: The user.
    code_hash: argon2id hash of the code.
    used_at: When it was used (each code works once).
    created_at: When it was generated.
  """

  __tablename__ = 'recovery_code'

  user_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('user.id', ondelete='CASCADE'), index=True)
  code_hash: orm.Mapped[str] = orm.mapped_column(sa.String(255))
  used_at: orm.Mapped[dt.datetime | None]
  created_at: orm.Mapped[dt.datetime] = orm.mapped_column(default=utcnow)
