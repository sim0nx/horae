"""Tests for backend.security.secretbox."""

import base64
import os

import pytest

from backend.security import secretbox
from backend.security.secretbox import DecryptionError, MasterKeyError, SecretBox


@pytest.fixture
def box() -> SecretBox:
  return SecretBox({1: os.urandom(32)})


def test_roundtrip_with_context(box: SecretBox) -> None:
  token = box.encrypt(b'secret', context='signing_key:1')

  assert token.startswith('pyt1:1:')
  assert b'secret' not in token.encode()
  assert box.decrypt(token, context='signing_key:1') == b'secret'


def test_nonce_is_random(box: SecretBox) -> None:
  assert box.encrypt(b'x', context='c') != box.encrypt(b'x', context='c')


@pytest.mark.parametrize('context', ['signing_key:2', ''])
def test_wrong_context_fails(box: SecretBox, context: str) -> None:
  token = box.encrypt(b'secret', context='signing_key:1')

  with pytest.raises(DecryptionError, match='does not authenticate'):
    box.decrypt(token, context=context)


def test_tampered_ciphertext_fails(box: SecretBox) -> None:
  token = box.encrypt(b'secret', context='c')
  tag, version, payload = token.split(':')
  flipped = payload[:-2] + ('A' if payload[-2] != 'A' else 'B') + payload[-1]

  with pytest.raises(DecryptionError):
    box.decrypt(f'{tag}:{version}:{flipped}', context='c')


@pytest.mark.parametrize('token', ['garbage', 'pyt1:x:abc', 'xxx1:1:AAAA', 'pyt1:9:AAAA'])
def test_malformed_or_unknown_tokens_fail(box: SecretBox, token: str) -> None:
  with pytest.raises(DecryptionError):
    box.decrypt(token, context='c')


def test_key_rotation() -> None:
  old_key, new_key = os.urandom(32), os.urandom(32)
  old_token = SecretBox({1: old_key}).encrypt(b'secret', context='c')

  rotated = SecretBox({1: old_key, 2: new_key})

  assert rotated.current_version == 2
  assert rotated.needs_reencryption(old_token)
  assert rotated.decrypt(old_token, context='c') == b'secret'
  new_token = rotated.encrypt(b'secret', context='c')
  assert new_token.startswith('pyt1:2:')
  assert not rotated.needs_reencryption(new_token)


def test_from_key_uses_version_1() -> None:
  box = SecretBox.from_key(os.urandom(32))

  assert box.current_version == 1
  assert box.encrypt(b'x', context='c').startswith('pyt1:1:')


@pytest.mark.parametrize('size', [0, 16, 31, 33])
def test_keys_must_be_32_bytes(size: int) -> None:
  with pytest.raises(MasterKeyError, match='32-byte'):
    SecretBox.from_key(os.urandom(size))


def test_generate_key_is_32_random_bytes() -> None:
  keys = {secretbox.generate_key() for _ in range(5)}

  assert len(keys) == 5
  assert all(len(base64.urlsafe_b64decode(key)) == 32 for key in keys)
