"""Confirming who sits at the browser before changes that outlast the session.

Somebody with a stolen session must not be able to create an app password, link a sign-on account or change the password
or the second factors. These need a fresh proof, by any means the account has: the password, a code of the authenticator
app, a security key, or a new sign-in at the single sign-on provider. It then holds for a few minutes.
"""

import datetime as dt
import enum
from typing import Annotated

import fastapi
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api import state as app_state
from backend.api.problems import Problem
from backend.auth import mfa
from backend.auth.principal import Principal, SessionPrincipal, get_principal
from backend.db.base import utcnow
from backend.db.engine import DbSession
from backend.db.models import OidcIdentity, User, UserSession
from backend.settings import Settings

LIFETIME = dt.timedelta(minutes=5)


class ConfirmationMethod(enum.StrEnum):
  """Ways to confirm.

  Attributes:
    PASSWORD: The account password.
    TOTP: A code of the authenticator app.
    WEBAUTHN: A security key or passkey.
    OIDC: A new sign-in at the single sign-on provider.
  """

  PASSWORD = 'password'  # noqa: S105  # the name of a method
  TOTP = 'totp'
  WEBAUTHN = 'webauthn'
  OIDC = 'oidc'


def is_confirmed(user_session: UserSession | None) -> bool:
  """Whether a session was confirmed a moment ago.

  Args:
    user_session: The session.

  Returns:
    True if sensitive changes are allowed.
  """
  return user_session is not None and user_session.confirmed_at is not None and utcnow() - user_session.confirmed_at < LIFETIME


async def methods(session: AsyncSession, user: User, settings: Settings) -> list[ConfirmationMethod]:
  """What an account can confirm with.

  Args:
    session: The database session.
    user: The user.
    settings: Application settings.

  Returns:
    The methods that are set up and work on this server.
  """
  factors = await mfa.methods(session, user)
  found = []
  if user.password_hash is not None and user.allow_password:
    found.append(ConfirmationMethod.PASSWORD)
  if mfa.MfaMethod.TOTP in factors:
    found.append(ConfirmationMethod.TOTP)
  if mfa.MfaMethod.WEBAUTHN in factors and settings.webauthn.rp_id is not None and settings.webauthn.origins:
    found.append(ConfirmationMethod.WEBAUTHN)
  linked = sa.select(OidcIdentity.id).where(OidcIdentity.user_id == user.id, OidcIdentity.issuer == settings.oidc.issuer)
  if settings.oidc.enabled and user.allow_oidc and await session.scalar(linked.limit(1)) is not None:
    found.append(ConfirmationMethod.OIDC)
  return found


async def require_confirmation(request: fastapi.Request, session: DbSession, principal: SessionPrincipal) -> Principal:
  """Dependency: the browser session was confirmed a moment ago.

  Args:
    request: The current request.
    session: The database session.
    principal: The caller.

  Returns:
    The caller.

  Raises:
    Problem: 403 with the possible methods in `confirmation`, so that the web interface can ask and repeat the request.
  """
  user_session = await session.get(UserSession, principal.session_id) if principal.session_id is not None else None
  if not is_confirmed(user_session):
    user = await session.get(User, principal.id)
    offered = await methods(session, user, app_state.settings(request)) if user is not None else []
    raise Problem(403, 'Confirmation required', 'confirm that it is you', confirmation=[item.value for item in offered])
  return principal


# a browser session that was confirmed a moment ago; also while the account has a pending action (choosing a password)
ConfirmedPrincipal = Annotated[Principal, fastapi.Depends(require_confirmation)]


def _unrestricted(principal: ConfirmedPrincipal) -> Principal:
  return get_principal(principal)


# the same, without a pending action
ConfirmedUser = Annotated[Principal, fastapi.Depends(_unrestricted)]
