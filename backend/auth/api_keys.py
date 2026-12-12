"""API key tokens: `hor_<key id>_<secret>`, shown once; the database stores the SHA-256 of the secret.

The secret has 256 bits of entropy, so a fast hash is sufficient (argon2 would only slow down every pip/uv request).
"""

import dataclasses
import hashlib
import hmac
import re
import secrets
import string

PREFIX = 'hor'
KEY_ID_LENGTH = 12
SECRET_BYTES = 32
SECRET_LENGTH = 43  # base62 of 256 bits
_ALPHABET = string.ascii_letters + string.digits
_TOKEN_RE = re.compile(rf'^{PREFIX}_([A-Za-z0-9]{{{KEY_ID_LENGTH}}})_([A-Za-z0-9]{{{SECRET_LENGTH}}})$')
# a well-formed but unknown token is still hashed, so lookups take the same time either way
_DUMMY_HASH = hashlib.sha256(b'dummy').hexdigest()


def _base62(data: bytes) -> str:
  number = int.from_bytes(data, 'big')
  digits = []
  while number:
    number, remainder = divmod(number, 62)
    digits.append(_ALPHABET[remainder])
  return ''.join(reversed(digits)).rjust(SECRET_LENGTH, _ALPHABET[0])


@dataclasses.dataclass(frozen=True, slots=True)
class NewKey:
  """A freshly generated key: `token` goes to the user once, `key_id` and `secret_hash` into the database.

  Attributes:
    token: The full token.
    key_id: Its public part.
    secret_hash: SHA-256 of its secret part.
  """

  token: str
  key_id: str
  secret_hash: str


def hash_secret(secret: str) -> str:
  """Stored form of the secret part.

  Args:
    secret: The secret part of a token.

  Returns:
    Its SHA-256 (hex).
  """
  return hashlib.sha256(secret.encode()).hexdigest()


def generate() -> NewKey:
  """Create a new random key.

  Returns:
    The key.
  """
  key_id = ''.join(secrets.choice(_ALPHABET) for _ in range(KEY_ID_LENGTH))
  secret = _base62(secrets.token_bytes(SECRET_BYTES))
  return NewKey(token=f'{PREFIX}_{key_id}_{secret}', key_id=key_id, secret_hash=hash_secret(secret))


def parse(token: str) -> tuple[str, str] | None:
  """Split a token into its parts.

  Args:
    token: A candidate token.

  Returns:
    (key id, secret), or None if it is not an API key.
  """
  match = _TOKEN_RE.match(token.strip())
  return (str(match.group(1)), str(match.group(2))) if match is not None else None


def secret_matches(secret: str, stored_hash: str | None) -> bool:
  """Constant-time comparison; with `stored_hash=None` (unknown key) a dummy comparison keeps the timing equal.

  Args:
    secret: The secret part of the presented token.
    stored_hash: The stored hash, or None for an unknown key.

  Returns:
    True if the secret matches.
  """
  return hmac.compare_digest(hash_secret(secret), stored_hash or _DUMMY_HASH) and stored_hash is not None
