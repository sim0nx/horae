"""Tests for backend.auth.passwords (argon2id, policy)."""

import pytest

from backend.auth import passwords
from tests.conftest import STRONG_PASSWORD

pytestmark = pytest.mark.anyio


def test_strong_password_passes() -> None:
  passwords.check_policy(STRONG_PASSWORD, full_name='Ada Lovelace', email='ada@example.org')


@pytest.mark.parametrize(
  ('password', 'problem'),
  [
    ('Short-1a', 'at least 16'),
    ('a' * 300 + 'A1-', 'at most 256'),
    ('CORRECT-HORSE-BATTERY-9', 'lowercase'),
    ('correct-horse-battery-9', 'uppercase'),
    ('Correct-Horse-Battery-X', 'digit'),
    ('CorrectHorseBattery99', 'symbol'),
    ('Correct horse battery 9', 'symbol'),
  ],
)
def test_policy_violations(password: str, problem: str) -> None:
  with pytest.raises(passwords.PasswordPolicyError) as exc_info:
    passwords.check_policy(password)
  assert any(problem in item for item in exc_info.value.problems)


@pytest.mark.parametrize('password', ['Lovelace-Horse-99x', 'X-ADA.LOVELACE-99x', 'aDa-lovelace-Horse-9', 'Battery-9-AdaL0ve-xx-ada'])
def test_policy_rejects_name_or_email(password: str) -> None:
  with pytest.raises(passwords.PasswordPolicyError, match='name or e-mail'):
    passwords.check_policy(password, full_name='Ada Lovelace', email='ada.lovelace@example.org')


def test_policy_reports_all_problems() -> None:
  with pytest.raises(passwords.PasswordPolicyError) as exc_info:
    passwords.check_policy('abc')
  assert len(exc_info.value.problems) == 4


async def test_hash_and_verify() -> None:
  password_hash = await passwords.hash_password(STRONG_PASSWORD)

  assert password_hash.startswith('$argon2id$v=19$m=65536,t=3,p=4$')
  assert await passwords.verify_password(password_hash, STRONG_PASSWORD)
  assert not await passwords.verify_password(password_hash, STRONG_PASSWORD + 'x')
  assert not passwords.needs_rehash(password_hash)


async def test_verify_normalises_unicode() -> None:
  password_hash = await passwords.hash_password('Ｃorrect-Horse-Battery-9')  # noqa: RUF001  # deliberately a fullwidth C

  assert await passwords.verify_password(password_hash, STRONG_PASSWORD)


@pytest.mark.parametrize('stored', [None, 'not-a-hash'])
async def test_verify_without_valid_hash_is_false(stored: str | None) -> None:
  assert not await passwords.verify_password(stored, STRONG_PASSWORD)


async def test_verify_rejects_overlong_input_without_hashing_it() -> None:
  assert not await passwords.verify_password(await passwords.hash_password(STRONG_PASSWORD), 'x' * 10_000)


def test_old_parameters_need_rehash() -> None:
  weak = '$argon2id$v=19$m=1024,t=1,p=1$c29tZXNhbHQ$1YcJ4oLzvGaLZ0Pj9h5Gzw'
  assert passwords.needs_rehash(weak)
