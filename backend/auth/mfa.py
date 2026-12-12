"""Second factors: TOTP (RFC 6238), single-use recovery codes, WebAuthn; MFA enforcement."""

import base64
import enum
import hmac
import json
import secrets
import time
import uuid
from typing import Any

import pyotp
import sqlalchemy as sa
import webauthn
from sqlalchemy.ext.asyncio import AsyncSession
from webauthn.helpers import structs as webauthn_structs

from backend.api.problems import Problem
from backend.auth import passwords
from backend.db.base import utcnow
from backend.db.models import RecoveryCode, Setting, TotpCredential, User, WebAuthnCredential
from backend.security.secretbox import SecretBox
from backend.settings import WebAuthnSettings

TOTP_ISSUER = 'horae'
TOTP_INTERVAL = 30
TOTP_DIGITS = 6
# accept the previous and the next time step (clock drift)
TOTP_WINDOW = 1
RECOVERY_CODE_COUNT = 10
MAX_RECOVERY_CODE_LENGTH = 20
REQUIRE_MFA_SETTING = 'security.require_mfa'


class MfaMethod(enum.StrEnum):
  """Names used in the API.

  Attributes:
    TOTP: Authenticator app.
    WEBAUTHN: Security key or passkey.
    RECOVERY: Single-use recovery code.
  """

  TOTP = 'totp'
  WEBAUTHN = 'webauthn'
  RECOVERY = 'recovery'


# --- policy ----------------------------------------------------------------------------------------------------------


async def global_mfa_required(session: AsyncSession) -> bool:
  """Admin setting: every password login needs a second factor.

  Args:
    session: The database session.

  Returns:
    The setting's value.
  """
  setting = await session.get(Setting, REQUIRE_MFA_SETTING)
  return bool(setting and setting.value)


async def set_global_mfa_required(session: AsyncSession, *, required: bool) -> None:
  """Change the admin setting.

  Args:
    session: The database session.
    required: The new value.
  """
  setting = await session.get(Setting, REQUIRE_MFA_SETTING)
  if setting is None:
    session.add(Setting(key=REQUIRE_MFA_SETTING, value=required))
  else:
    setting.value = required
  await session.flush()


async def mfa_required(session: AsyncSession, user: User) -> bool:
  """Whether password logins of this user need a second factor (OIDC logins never do).

  Args:
    session: The database session.
    user: The user.

  Returns:
    True if a second factor is required.
  """
  return user.otp_required or await global_mfa_required(session)


async def _count(session: AsyncSession, query: sa.Select[Any]) -> int:
  return await session.scalar(sa.select(sa.func.count()).select_from(query.subquery())) or 0


async def methods(session: AsyncSession, user: User) -> list[MfaMethod]:
  """Second factors the user has set up (recovery codes count only next to a real factor).

  Args:
    session: The database session.
    user: The user.

  Returns:
    The method names.
  """
  found: list[MfaMethod] = []
  totp = await session.get(TotpCredential, user.id)
  if totp is not None and totp.confirmed_at is not None:
    found.append(MfaMethod.TOTP)
  if await _count(session, sa.select(WebAuthnCredential.id).where(WebAuthnCredential.user_id == user.id)):
    found.append(MfaMethod.WEBAUTHN)
  if found and await _count(session, sa.select(RecoveryCode.id).where(RecoveryCode.user_id == user.id, RecoveryCode.used_at.is_(None))):
    found.append(MfaMethod.RECOVERY)
  return found


async def has_second_factor(session: AsyncSession, user: User) -> bool:
  """Whether TOTP or WebAuthn is set up.

  Args:
    session: The database session.
    user: The user.

  Returns:
    True if a real second factor exists.
  """
  return bool({MfaMethod.TOTP, MfaMethod.WEBAUTHN} & set(await methods(session, user)))


async def _changed_one(session: AsyncSession, query: sa.Update) -> bool:
  result = await session.execute(query.execution_options(synchronize_session='fetch'))
  return bool(getattr(result, 'rowcount', 0) == 1)


# --- TOTP ------------------------------------------------------------------------------------------------------------


def _totp_context(user_id: uuid.UUID) -> str:
  return f'totp_credential:{user_id}'


async def start_totp(session: AsyncSession, secretbox: SecretBox, user: User) -> tuple[str, str]:
  """Create (or replace an unconfirmed) TOTP secret.

  Args:
    session: The database session.
    secretbox: Encrypts the secret at rest.
    user: The user.

  Returns:
    (secret, otpauth URI) for the authenticator app.

  Raises:
    Problem: 409 if TOTP is already set up.
  """
  existing = await session.get(TotpCredential, user.id)
  if existing is not None and existing.confirmed_at is not None:
    raise Problem(409, 'Conflict', 'TOTP is already set up; remove it first')
  secret = pyotp.random_base32()
  encrypted = secretbox.encrypt(secret.encode(), context=_totp_context(user.id))
  if existing is None:
    session.add(TotpCredential(user_id=user.id, secret_encrypted=encrypted))
  else:
    existing.secret_encrypted = encrypted
    existing.last_used_step = None
  await session.flush()
  uri = pyotp.TOTP(secret, digits=TOTP_DIGITS, interval=TOTP_INTERVAL).provisioning_uri(name=user.email, issuer_name=TOTP_ISSUER)
  return secret, uri


async def _use_totp_code(session: AsyncSession, secretbox: SecretBox, credential: TotpCredential, code: str) -> bool:
  code = code.strip().replace(' ', '')
  if len(code) != TOTP_DIGITS or not code.isascii() or not code.isdigit():
    return False
  secret = secretbox.decrypt(credential.secret_encrypted, context=_totp_context(credential.user_id)).decode()
  totp = pyotp.TOTP(secret, digits=TOTP_DIGITS, interval=TOTP_INTERVAL)
  current_step = int(time.time() // TOTP_INTERVAL)
  for step in range(current_step - TOTP_WINDOW, current_step + TOTP_WINDOW + 1):
    if credential.last_used_step is not None and step <= credential.last_used_step:
      continue  # replay of an already used (or older) code
    if hmac.compare_digest(totp.generate_otp(step), code):
      # the database decides: of two requests with the same code at the same moment only one changes the row
      unused = sa.or_(TotpCredential.last_used_step.is_(None), TotpCredential.last_used_step < step)
      query = sa.update(TotpCredential).where(TotpCredential.user_id == credential.user_id, unused).values(last_used_step=step)
      return await _changed_one(session, query)
  return False


async def confirm_totp(session: AsyncSession, secretbox: SecretBox, user: User, code: str) -> list[str] | None:
  """Activate TOTP with a first valid code.

  Args:
    session: The database session.
    secretbox: Decrypts the secret.
    user: The user.
    code: The code from the authenticator app.

  Returns:
    New recovery codes if the user had none, else None.

  Raises:
    Problem: 409 without a setup in progress, 422 for a wrong code.
  """
  credential = await session.get(TotpCredential, user.id)
  if credential is None or credential.confirmed_at is not None:
    raise Problem(409, 'Conflict', 'no TOTP setup in progress')
  if not await _use_totp_code(session, secretbox, credential, code):
    raise Problem(422, 'Invalid code')
  credential.confirmed_at = utcnow()
  await session.flush()
  return await _ensure_recovery_codes(session, user)


async def verify_totp(session: AsyncSession, secretbox: SecretBox, user: User, code: str) -> bool:
  """Check a login code against the confirmed TOTP secret.

  Args:
    session: The database session.
    secretbox: Decrypts the secret.
    user: The user.
    code: The code from the authenticator app.

  Returns:
    True if the code is valid and not replayed.
  """
  credential = await session.get(TotpCredential, user.id)
  if credential is None or credential.confirmed_at is None:
    return False
  return await _use_totp_code(session, secretbox, credential, code)


async def remove_totp(session: AsyncSession, user: User) -> None:
  """Remove TOTP (the caller has re-authenticated).

  Args:
    session: The database session.
    user: The user.

  Raises:
    Problem: 404 if TOTP is not set up.
  """
  credential = await session.get(TotpCredential, user.id)
  if credential is None:
    raise Problem(404, 'TOTP is not set up')
  await session.delete(credential)
  await session.flush()
  await _cleanup_recovery_codes(session, user)


# --- recovery codes --------------------------------------------------------------------------------------------------


def _new_code() -> str:
  # 3 groups of 4 lowercase base32 characters: 60 random bits
  raw = base64.b32encode(secrets.token_bytes(10)).decode().lower()[:12]
  return '-'.join(raw[index : index + 4] for index in range(0, 12, 4))


async def regenerate_recovery_codes(session: AsyncSession, user: User) -> list[str]:
  """Replace all recovery codes; only hashes are stored.

  Args:
    session: The database session.
    user: The user.

  Returns:
    The plain codes (shown once).

  Raises:
    Problem: 409 without a real second factor.
  """
  if not await has_second_factor(session, user):
    raise Problem(409, 'Conflict', 'set up TOTP or a security key first')
  await session.execute(sa.delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
  codes = [_new_code() for _ in range(RECOVERY_CODE_COUNT)]
  for code in codes:
    session.add(RecoveryCode(user_id=user.id, code_hash=await passwords.hash_password(code)))
  await session.flush()
  return codes


async def _ensure_recovery_codes(session: AsyncSession, user: User) -> list[str] | None:
  if await _count(session, sa.select(RecoveryCode.id).where(RecoveryCode.user_id == user.id, RecoveryCode.used_at.is_(None))):
    return None
  return await regenerate_recovery_codes(session, user)


async def _cleanup_recovery_codes(session: AsyncSession, user: User) -> None:
  # recovery codes only make sense next to a real factor
  if not await has_second_factor(session, user):
    await session.execute(sa.delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
    await session.flush()


async def use_recovery_code(session: AsyncSession, user: User, code: str) -> bool:
  """Consume a recovery code (each works once).

  Args:
    session: The database session.
    user: The user.
    code: The code as typed.

  Returns:
    True if an unused code matched.
  """
  normalized = code.strip().lower()
  if len(normalized) > MAX_RECOVERY_CODE_LENGTH:
    return False
  rows = (await session.scalars(sa.select(RecoveryCode).where(RecoveryCode.user_id == user.id, RecoveryCode.used_at.is_(None)))).all()
  for row in rows:
    if await passwords.verify_password(row.code_hash, normalized):
      return await _changed_one(session, sa.update(RecoveryCode).where(RecoveryCode.id == row.id, RecoveryCode.used_at.is_(None)).values(used_at=utcnow()))
  return False


# --- WebAuthn --------------------------------------------------------------------------------------------------------


def _require_webauthn(settings: WebAuthnSettings) -> tuple[str, list[str]]:
  if settings.rp_id is None or not settings.rp_id.strip() or not settings.origins:
    raise Problem(503, 'Not configured', 'webauthn.rp_id and webauthn.origins are not set')
  return settings.rp_id, list(settings.origins)


def _b64url(data: bytes) -> str:
  return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def _from_b64url(text: str) -> bytes:
  return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


async def _credentials(session: AsyncSession, user: User) -> list[WebAuthnCredential]:
  return list((await session.scalars(sa.select(WebAuthnCredential).where(WebAuthnCredential.user_id == user.id))).all())


async def registration_options(session: AsyncSession, settings: WebAuthnSettings, user: User) -> tuple[str, dict[str, Any]]:
  """Start registering a security key.

  Args:
    session: The database session.
    settings: WebAuthn settings.
    user: The user.

  Returns:
    (challenge to keep server-side, options for navigator.credentials.create).
  """
  rp_id, _origins = _require_webauthn(settings)
  existing = await _credentials(session, user)
  options = webauthn.generate_registration_options(
    rp_id=rp_id,
    rp_name=settings.rp_name,
    user_id=user.id.bytes,
    user_name=user.email,
    user_display_name=user.full_name,
    exclude_credentials=[webauthn_structs.PublicKeyCredentialDescriptor(id=credential.credential_id) for credential in existing],
    authenticator_selection=webauthn_structs.AuthenticatorSelectionCriteria(
      resident_key=webauthn_structs.ResidentKeyRequirement.PREFERRED, user_verification=webauthn_structs.UserVerificationRequirement.PREFERRED
    ),
  )
  return _b64url(options.challenge), json.loads(webauthn.options_to_json(options))


async def register(
  session: AsyncSession, settings: WebAuthnSettings, user: User, *, challenge: str | None, credential: dict[str, Any], name: str
) -> WebAuthnCredential:
  """Verify the authenticator's response and store the new credential.

  Args:
    session: The database session.
    settings: WebAuthn settings.
    user: The user.
    challenge: The challenge kept from `registration_options`.
    credential: The browser's response.
    name: Label for the key.

  Returns:
    The stored credential.

  Raises:
    Problem: 409 without a registration in progress or for a known key, 422 if verification fails.
  """
  rp_id, origins = _require_webauthn(settings)
  if challenge is None:
    raise Problem(409, 'Conflict', 'no registration in progress')
  try:
    verified = webauthn.verify_registration_response(
      credential=credential, expected_challenge=_from_b64url(challenge), expected_rp_id=rp_id, expected_origin=origins
    )
  except Exception as exc:  # the library raises various exception types for invalid input
    raise Problem(422, 'Security key registration failed') from exc
  if await session.scalar(sa.select(WebAuthnCredential).where(WebAuthnCredential.credential_id == verified.credential_id)) is not None:
    raise Problem(409, 'Conflict', 'this security key is already registered')
  transports = credential.get('response', {}).get('transports') or credential.get('transports') or []
  row = WebAuthnCredential(
    user_id=user.id,
    credential_id=verified.credential_id,
    public_key=verified.credential_public_key,
    sign_count=verified.sign_count,
    transports=[str(item) for item in transports][:10],
    name=name,
  )
  session.add(row)
  await session.flush()
  return row


async def authentication_options(session: AsyncSession, settings: WebAuthnSettings, user: User) -> tuple[str, dict[str, Any]]:
  """Start a WebAuthn login step.

  Args:
    session: The database session.
    settings: WebAuthn settings.
    user: The user.

  Returns:
    (challenge to keep server-side, options for navigator.credentials.get).

  Raises:
    Problem: 409 if the user has no security key.
  """
  rp_id, _origins = _require_webauthn(settings)
  credentials = await _credentials(session, user)
  if not credentials:
    raise Problem(409, 'Conflict', 'no security key registered')
  options = webauthn.generate_authentication_options(
    rp_id=rp_id,
    allow_credentials=[webauthn_structs.PublicKeyCredentialDescriptor(id=credential.credential_id) for credential in credentials],
    user_verification=webauthn_structs.UserVerificationRequirement.PREFERRED,
  )
  return _b64url(options.challenge), json.loads(webauthn.options_to_json(options))


async def authenticate(session: AsyncSession, settings: WebAuthnSettings, user: User, challenge: str | None, credential: dict[str, Any]) -> bool:
  """Verify a WebAuthn assertion of one of the user's credentials.

  Args:
    session: The database session.
    settings: WebAuthn settings.
    user: The user.
    challenge: The challenge kept from `authentication_options`.
    credential: The browser's response.

  Returns:
    True if the assertion is valid.
  """
  rp_id, origins = _require_webauthn(settings)
  if challenge is None:
    return False
  try:
    credential_id = _from_b64url(str(credential.get('rawId') or credential.get('id') or ''))
  except ValueError:
    return False
  row = await session.scalar(sa.select(WebAuthnCredential).where(WebAuthnCredential.user_id == user.id, WebAuthnCredential.credential_id == credential_id))
  if row is None:
    return False
  try:
    verified = webauthn.verify_authentication_response(
      credential=credential,
      expected_challenge=_from_b64url(challenge),
      expected_rp_id=rp_id,
      expected_origin=origins,
      credential_public_key=row.public_key,
      credential_current_sign_count=row.sign_count,
    )
  except Exception:  # noqa: BLE001  # invalid signature, origin, challenge or a sign-count regression (cloned key)
    return False
  row.sign_count = verified.new_sign_count
  row.last_used_at = utcnow()
  await session.flush()
  return True


async def remove_webauthn(session: AsyncSession, user: User, credential_id: uuid.UUID) -> None:
  """Remove one of the user's security keys (the caller has re-authenticated).

  Args:
    session: The database session.
    user: The user.
    credential_id: The credential's row id.

  Raises:
    Problem: 404 if the key does not exist or belongs to someone else.
  """
  row = await session.get(WebAuthnCredential, credential_id)
  if row is None or row.user_id != user.id:
    raise Problem(404, 'Security key not found')
  await session.delete(row)
  await session.flush()
  await _cleanup_recovery_codes(session, user)
