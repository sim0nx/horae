"""A software WebAuthn authenticator (P-256, `none` attestation) for tests."""

import base64
import hashlib
import json
import os
import struct
from typing import Any

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec


def b64url(data: bytes) -> str:
  return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def from_b64url(text: str) -> bytes:
  return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


class SoftAuthenticator:
  """Creates registration and assertion responses like a browser + security key would."""

  def __init__(self, rp_id: str, origin: str) -> None:
    self.rp_id = rp_id
    self.origin = origin
    self.private_key = ec.generate_private_key(ec.SECP256R1())
    self.credential_id = os.urandom(32)
    self.sign_count = 0

  def _client_data(self, kind: str, challenge: str, origin: str | None) -> bytes:
    return json.dumps({'type': kind, 'challenge': challenge, 'origin': origin or self.origin, 'crossOrigin': False}).encode()

  def _cose_public_key(self) -> bytes:
    numbers = self.private_key.public_key().public_numbers()
    return cbor2.dumps({1: 2, 3: -7, -1: 1, -2: numbers.x.to_bytes(32, 'big'), -3: numbers.y.to_bytes(32, 'big')})

  def register(self, options: dict[str, Any], *, origin: str | None = None) -> dict[str, Any]:
    """Answer navigator.credentials.create(options)."""
    client_data = self._client_data('webauthn.create', options['challenge'], origin)
    flags = 0x01 | 0x04 | 0x40  # user present, user verified, attested credential data
    attested = bytes(16) + struct.pack('>H', len(self.credential_id)) + self.credential_id + self._cose_public_key()
    auth_data = hashlib.sha256(self.rp_id.encode()).digest() + bytes([flags]) + struct.pack('>I', self.sign_count) + attested
    attestation = cbor2.dumps({'fmt': 'none', 'attStmt': {}, 'authData': auth_data})
    return {
      'id': b64url(self.credential_id),
      'rawId': b64url(self.credential_id),
      'type': 'public-key',
      'response': {'clientDataJSON': b64url(client_data), 'attestationObject': b64url(attestation), 'transports': ['usb']},
    }

  def assertion(self, options: dict[str, Any], *, origin: str | None = None, sign_count: int | None = None) -> dict[str, Any]:
    """Answer navigator.credentials.get(options)."""
    self.sign_count = self.sign_count + 1 if sign_count is None else sign_count
    client_data = self._client_data('webauthn.get', options['challenge'], origin)
    auth_data = hashlib.sha256(self.rp_id.encode()).digest() + bytes([0x01 | 0x04]) + struct.pack('>I', self.sign_count)
    signature = self.private_key.sign(auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256()))
    return {
      'id': b64url(self.credential_id),
      'rawId': b64url(self.credential_id),
      'type': 'public-key',
      'response': {'clientDataJSON': b64url(client_data), 'authenticatorData': b64url(auth_data), 'signature': b64url(signature), 'userHandle': None},
    }
