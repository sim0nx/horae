"""Password hashing (argon2id) and the password policy.

Hashing costs tens of milliseconds of CPU and 64 MiB of memory, so the async functions run it in a worker thread and
the event loop keeps serving other requests.
"""

import asyncio
import contextlib
import re
import unicodedata

import argon2
from argon2 import exceptions as argon2_exceptions

MIN_LENGTH = 16
MAX_LENGTH = 256
# name/e-mail fragments shorter than this are too common to reject ("al", "jo")
MIN_PERSONAL_TOKEN_LENGTH = 3

# argon2id, RFC 9106 "second recommended" (low-memory) profile: t=3, m=64 MiB, p=4
_hasher = argon2.PasswordHasher.from_parameters(argon2.profiles.RFC_9106_LOW_MEMORY)
# verified against for unknown users, so a login for a non-existent account costs the same time
_DUMMY_HASH = _hasher.hash('dummy password for timing equalisation')


class PasswordPolicyError(ValueError):
  """The password violates the policy; `problems` lists every violated rule.

  Args:
    problems: Every violated rule, so the user can fix them at once.
  """

  def __init__(self, problems: list[str]) -> None:
    super().__init__('; '.join(problems))
    self.problems = problems


def normalize(password: str) -> str:
  """NFKC-normalise, so visually identical passwords hash identically.

  Args:
    password: The password as typed.

  Returns:
    The normalised password.
  """
  return unicodedata.normalize('NFKC', password)


def _personal_tokens(full_name: str, email: str) -> set[str]:
  local_part = email.split('@', 1)[0]
  candidates = [local_part, *re.split(r'[\W_]+', local_part), *re.split(r'[\W_]+', full_name)]
  return {token.casefold() for token in candidates if len(token) >= MIN_PERSONAL_TOKEN_LENGTH}


def check_policy(password: str, *, full_name: str = '', email: str = '') -> None:
  """Validate a new password: 16-256 characters, lower + upper + digit + symbol, not containing the name or e-mail.

  Args:
    password: The new password.
    full_name: The user's name.
    email: The user's e-mail address.

  Raises:
    PasswordPolicyError: Listing every violated rule.
  """
  password = normalize(password)
  problems = []
  if len(password) < MIN_LENGTH:
    problems.append(f'must be at least {MIN_LENGTH} characters long')
  if len(password) > MAX_LENGTH:
    problems.append(f'must be at most {MAX_LENGTH} characters long')
  if not any(char.islower() for char in password):
    problems.append('must contain a lowercase letter')
  if not any(char.isupper() for char in password):
    problems.append('must contain an uppercase letter')
  if not any(char.isdigit() for char in password):
    problems.append('must contain a digit')
  if not any(not char.isalnum() and not char.isspace() for char in password):
    problems.append('must contain a symbol')
  folded = password.casefold()
  if any(token in folded for token in _personal_tokens(full_name, email)):
    problems.append('must not contain your name or e-mail address')
  if problems:
    raise PasswordPolicyError(problems)


def _hash(password: str) -> str:
  return _hasher.hash(normalize(password))


def _verify_dummy() -> None:
  with contextlib.suppress(argon2_exceptions.VerificationError):
    _hasher.verify(_DUMMY_HASH, 'x')


def _verify(password_hash: str | None, password: str) -> bool:
  if len(password) > MAX_LENGTH or password_hash is None:
    _verify_dummy()
    return False
  try:
    return _hasher.verify(password_hash, normalize(password))
  except (argon2_exceptions.VerificationError, argon2_exceptions.InvalidHashError):
    return False


async def hash_password(password: str) -> str:
  """Hash a password with argon2id (the policy is not checked here).

  Args:
    password: The password.

  Returns:
    The encoded argon2id hash.
  """
  return await asyncio.to_thread(_hash, password)


async def verify_password(password_hash: str | None, password: str) -> bool:
  """Check a password; with `password_hash=None` a dummy hash is verified to keep the timing constant.

  Args:
    password_hash: The stored hash, or None for an unknown user or a user without a password.
    password: The password to check.

  Returns:
    True if the password matches.
  """
  return await asyncio.to_thread(_verify, password_hash, password)


def needs_rehash(password_hash: str) -> bool:
  """Whether the hash uses outdated parameters (rehash after a successful login).

  Args:
    password_hash: The stored hash.

  Returns:
    True if it should be recomputed with the current parameters.
  """
  return _hasher.check_needs_rehash(password_hash)
