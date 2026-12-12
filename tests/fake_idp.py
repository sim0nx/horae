"""A fake OpenID Connect provider behind an httpx2.MockTransport (authorization code + PKCE, signed ID tokens)."""

import base64
import json
import secrets
import time
import urllib.parse
from typing import Any

import httpx2
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from joserfc import jwk, jwt

ISSUER = 'https://idp.example'
CLIENT_ID = 'horae'
CLIENT_SECRET = 'idp-client-secret'  # noqa: S105  # test-only


def _b64json(part: dict[str, Any]) -> str:
  return base64.urlsafe_b64encode(json.dumps(part).encode()).rstrip(b'=').decode()


class FakeProvider:
  """Records authorization requests and answers discovery, JWKS, token and userinfo requests."""

  def __init__(self) -> None:
    self.key = jwk.RSAKey.generate_key(2048, parameters={'kid': 'k1'})
    self.codes: dict[str, dict[str, Any]] = {}
    self.token_overrides: dict[str, Any] = {}
    self.header_overrides: dict[str, Any] = {}
    self.signing_key: Any = self.key
    self.userinfo: dict[str, Any] | None = None

  # the browser side: what the provider does when the user logs in on its pages
  def authorize(self, url: str, claims: dict[str, Any]) -> str:
    """Accept an authorization request URL and return the code the provider would redirect back with."""
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    assert query['response_type'] == 'code'
    assert query['client_id'] == CLIENT_ID
    assert query['code_challenge_method'] == 'S256'
    code = secrets.token_urlsafe(16)
    self.codes[code] = {'nonce': query['nonce'], 'challenge': query['code_challenge'], 'redirect_uri': query['redirect_uri'], 'claims': claims}
    return code

  def _id_token(self, entry: dict[str, Any]) -> str:
    now = int(time.time())
    claims = {'iss': ISSUER, 'aud': CLIENT_ID, 'iat': now, 'exp': now + 300, 'nonce': entry['nonce'], **entry['claims'], **self.token_overrides}
    header: dict[str, Any] = {'alg': 'RS256', 'kid': 'k1', **self.header_overrides}
    if self.header_overrides.get('alg') == 'none':
      return f'{_b64json(header)}.{_b64json(claims)}.'
    return jwt.encode(header, claims, self.signing_key)

  def handle(self, request: httpx2.Request) -> httpx2.Response:  # noqa: PLR0911  # one branch per endpoint
    """MockTransport handler."""
    path = request.url.path
    if path == '/.well-known/openid-configuration':
      return httpx2.Response(
        200,
        json={
          'issuer': ISSUER,
          'authorization_endpoint': f'{ISSUER}/authorize',
          'token_endpoint': f'{ISSUER}/token',
          'jwks_uri': f'{ISSUER}/jwks',
          'userinfo_endpoint': f'{ISSUER}/userinfo',
          'code_challenge_methods_supported': ['S256'],
        },
      )
    if path == '/jwks':
      return httpx2.Response(200, json={'keys': [self.key.as_dict(private=False)]})
    if path == '/token':
      expected = 'Basic ' + base64.b64encode(f'{CLIENT_ID}:{CLIENT_SECRET}'.encode()).decode()
      if request.headers.get('authorization') != expected:
        return httpx2.Response(401, json={'error': 'invalid_client'})
      form = dict(urllib.parse.parse_qsl(request.content.decode()))
      entry = self.codes.pop(form.get('code', ''), None)
      if entry is None or form.get('grant_type') != 'authorization_code' or form.get('redirect_uri') != entry['redirect_uri']:
        return httpx2.Response(400, json={'error': 'invalid_grant'})
      if create_s256_code_challenge(form.get('code_verifier', '')) != entry['challenge']:
        return httpx2.Response(400, json={'error': 'invalid_grant', 'error_description': 'PKCE'})
      return httpx2.Response(200, json={'id_token': self._id_token(entry), 'access_token': 'at-' + entry['claims']['sub'], 'token_type': 'Bearer'})
    if path == '/userinfo' and self.userinfo is not None:
      return httpx2.Response(200, json=self.userinfo)
    return httpx2.Response(404)
