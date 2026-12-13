"""OIDC identities, pending logins and claim -> role mappings."""

import datetime as dt
import enum
import uuid

import sqlalchemy as sa
from sqlalchemy import orm

from backend.db.base import Base, UUIDPrimaryKeyMixin, enum_column, utcnow
from backend.db.models.user import Role


class LinkedVia(enum.StrEnum):
  """How an OIDC identity got attached to a user.

  Attributes:
    LOGIN: Account created by the first OIDC login.
    EMAIL: Auto-linked by verified e-mail.
    SELF: The logged-in user connected it.
    ADMIN: Linked by an admin.
  """

  LOGIN = 'login'
  EMAIL = 'email'
  SELF = 'self'
  ADMIN = 'admin'


class OidcIdentity(UUIDPrimaryKeyMixin, Base):
  """An (issuer, subject) pair belonging to a user.

  Attributes:
    user_id: The user.
    issuer: The provider's issuer identifier.
    subject: The user's subject at the provider.
    linked_via: How it was linked.
    created_at: When it was linked.
    last_login_at: Last login through it.
  """

  __tablename__ = 'oidc_identity'
  __table_args__ = (sa.UniqueConstraint('issuer', 'subject'),)

  user_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('user.id', ondelete='CASCADE'), index=True)
  issuer: orm.Mapped[str] = orm.mapped_column(sa.String(500))
  subject: orm.Mapped[str] = orm.mapped_column(sa.String(255))
  linked_via: orm.Mapped[LinkedVia] = orm.mapped_column(enum_column(LinkedVia, 'oidc_linked_via'))
  created_at: orm.Mapped[dt.datetime] = orm.mapped_column(default=utcnow)
  last_login_at: orm.Mapped[dt.datetime | None]


class OidcPurpose(enum.StrEnum):
  """What a pending OIDC round trip is for.

  Attributes:
    LOGIN: Log in (or create the account).
    LINK: Connect the provider account to the logged-in user.
    CONFIRM: Sign in again to confirm a sensitive change.
  """

  LOGIN = 'login'
  LINK = 'link'
  CONFIRM = 'confirm'


class OidcLoginState(Base):
  """A pending authorization request (state, nonce, PKCE verifier); single use, short-lived.

  Attributes:
    state_hash: SHA-256 of the `state` value (the raw value only travels in the URL and a cookie).
    nonce: Expected ID token nonce.
    code_verifier: PKCE verifier.
    purpose: Login, link or confirm.
    user_id: The user to link to or who confirms.
    session_id: The browser session to confirm. The provider's redirect comes without the session cookie (SameSite=Strict).
    expires_at: End of validity.
  """

  __tablename__ = 'oidc_login_state'

  state_hash: orm.Mapped[str] = orm.mapped_column(sa.String(64), primary_key=True)
  nonce: orm.Mapped[str] = orm.mapped_column(sa.String(128))
  code_verifier: orm.Mapped[str] = orm.mapped_column(sa.String(128))
  purpose: orm.Mapped[OidcPurpose] = orm.mapped_column(enum_column(OidcPurpose, 'oidc_purpose'))
  user_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(sa.ForeignKey('user.id', ondelete='CASCADE'))
  session_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(sa.ForeignKey('user_session.id', ondelete='CASCADE'))
  expires_at: orm.Mapped[dt.datetime]


class OidcRoleMapping(UUIDPrimaryKeyMixin, Base):
  """Users whose roles claim contains `claim_value` get `role` (re-applied at every OIDC login).

  Attributes:
    claim_value: Value of the roles claim.
    role_id: The role.
    created_at: When the mapping was created.
    role: The role.
  """

  __tablename__ = 'oidc_role_mapping'
  __table_args__ = (sa.UniqueConstraint('claim_value', 'role_id'),)

  claim_value: orm.Mapped[str] = orm.mapped_column(sa.String(255))
  role_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('role.id', ondelete='CASCADE'))
  created_at: orm.Mapped[dt.datetime] = orm.mapped_column(default=utcnow)

  role: orm.Mapped[Role] = orm.relationship(lazy='selectin')
