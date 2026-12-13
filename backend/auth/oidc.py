"""OpenID Connect relying party: discovery, authorization request (PKCE, state, nonce), code exchange, ID token checks.

HTTP goes through httpx2 (async); JOSE (JWKS, JWT signature and claims) through joserfc; PKCE helpers from Authlib.
The issuer and every endpoint come from the settings and the provider's discovery document only.
"""

import asyncio
import hashlib
import time
import urllib.parse
from collections.abc import Awaitable
from typing import Any

import httpx2
import pydantic
from authlib.common.security import generate_token
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from joserfc import jwk, jwt
from joserfc.errors import JoseError
from joserfc.jwt import JWTClaimsRegistry

from backend.settings import OidcSettings

DISCOVERY_TTL_SECONDS = 3600
CLOCK_LEEWAY_SECONDS = 60
HTTP_TIMEOUT_SECONDS = 10
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_GROUPS = 200


class OidcError(Exception):
  """The provider answered unexpectedly or a token failed validation.

  Args:
    code: Safe to show to users (goes into the error redirect).
    message: Details for the log only.
  """

  def __init__(self, code: str, message: str) -> None:
    super().__init__(message)
    self.code = code


class ProviderMetadata(pydantic.BaseModel):
  """The parts of the discovery document we use.

  Attributes:
    model_config: Ignore unknown fields.
    issuer: The provider's issuer identifier.
    authorization_endpoint: Where the browser is sent.
    token_endpoint: Where the code is redeemed.
    jwks_uri: The provider's signing keys.
    userinfo_endpoint: Extra claims, if offered.
    code_challenge_methods_supported: PKCE methods.
  """

  model_config = pydantic.ConfigDict(extra='ignore', frozen=True)

  issuer: str
  authorization_endpoint: pydantic.HttpUrl
  token_endpoint: pydantic.HttpUrl
  jwks_uri: pydantic.HttpUrl
  userinfo_endpoint: pydantic.HttpUrl | None = None
  code_challenge_methods_supported: list[str] = []


class TokenResponse(pydantic.BaseModel):
  """Token endpoint answer.

  Attributes:
    model_config: Ignore unknown fields.
    id_token: The ID token.
    access_token: For the userinfo endpoint.
    token_type: Usually "Bearer".
  """

  model_config = pydantic.ConfigDict(extra='ignore')

  id_token: str
  access_token: str | None = None
  token_type: str | None = None


class OidcClaims(pydantic.BaseModel):
  """Validated identity of the provider user.

  Attributes:
    issuer: The provider.
    subject: The user's id at the provider.
    email: E-mail address (lower case), if given.
    email_verified: Whether the provider verified the address.
    name: Display name, if given.
    groups: Values of the roles claim.
    auth_time: When the person signed in at the provider (Unix time), if stated.
  """

  issuer: str
  subject: str
  email: str | None
  email_verified: bool
  name: str | None
  groups: list[str]
  auth_time: int | None = None


class AuthorizationRequest(pydantic.BaseModel):
  """Values to keep for the callback, plus the URL to send the browser to.

  Attributes:
    url: The provider's authorization URL with all parameters.
    state: Binds the callback to this request.
    nonce: Binds the ID token to this request.
    code_verifier: PKCE verifier.
  """

  url: str
  state: str
  nonce: str
  code_verifier: str


def hash_state(state: str) -> str:
  """Lookup key of a state value.

  Args:
    state: The state value.

  Returns:
    Its SHA-256 (hex).
  """
  return hashlib.sha256(state.encode()).hexdigest()


class OidcClient:
  """Relying-party logic for one configured provider.

  Args:
    settings: OIDC settings.
    transport: Lets tests plug in a fake provider.
  """

  def __init__(self, settings: OidcSettings, *, transport: httpx2.AsyncBaseTransport | None = None) -> None:
    self.settings = settings
    self._transport = transport
    self._lock = asyncio.Lock()
    self._metadata: ProviderMetadata | None = None
    self._metadata_at = 0.0
    self._jwks: jwk.KeySet | None = None

  # --- HTTP ----------------------------------------------------------------------------------------------------------

  def _client(self) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS, follow_redirects=False, transport=self._transport)

  @staticmethod
  async def _send(request: Awaitable[httpx2.Response], what: str) -> httpx2.Response:
    try:
      return await request
    except (httpx2.HTTPError, httpx2.InvalidURL) as exc:
      raise OidcError('provider_error', f'{what}: {type(exc).__name__}') from exc

  @staticmethod
  def _json(response: httpx2.Response, what: str) -> dict[str, Any]:
    if response.status_code != 200:
      raise OidcError('provider_error', f'{what}: HTTP {response.status_code}')
    if len(response.content) > MAX_RESPONSE_BYTES:
      raise OidcError('provider_error', f'{what}: response too large')
    try:
      data = response.json()
    except ValueError as exc:
      raise OidcError('provider_error', f'{what}: invalid JSON') from exc
    if not isinstance(data, dict):
      raise OidcError('provider_error', f'{what}: expected a JSON object')
    return data

  async def metadata(self) -> ProviderMetadata:
    """Discovery document (cached); its issuer must equal the configured one exactly.

    Returns:
      The provider metadata.

    Raises:
      OidcError: If the document cannot be fetched or is invalid.
    """
    async with self._lock:
      if self._metadata is not None and time.monotonic() - self._metadata_at < DISCOVERY_TTL_SECONDS:
        return self._metadata
    issuer = str(self.settings.issuer)
    url = issuer.rstrip('/') + '/.well-known/openid-configuration'
    async with self._client() as client:
      data = self._json(await self._send(client.get(url), 'discovery'), 'discovery')
    try:
      metadata = ProviderMetadata.model_validate(data)
    except pydantic.ValidationError as exc:
      raise OidcError('provider_error', 'discovery: invalid document') from exc
    if metadata.issuer != issuer:
      raise OidcError('provider_error', f'discovery: issuer mismatch {metadata.issuer!r} != {issuer!r}')
    async with self._lock:
      self._metadata, self._metadata_at, self._jwks = metadata, time.monotonic(), None
    return metadata

  async def _keyset(self, *, refresh: bool = False) -> jwk.KeySet:
    async with self._lock:
      if self._jwks is not None and not refresh:
        return self._jwks
    jwks_uri = str((await self.metadata()).jwks_uri)
    async with self._client() as client:
      data = self._json(await self._send(client.get(jwks_uri), 'jwks'), 'jwks')
    try:
      keyset = jwk.KeySet.import_key_set(data)  # ty: ignore[invalid-argument-type]  # validated by joserfc
    except (JoseError, ValueError, TypeError) as exc:
      raise OidcError('provider_error', 'jwks: invalid key set') from exc
    async with self._lock:
      self._jwks = keyset
    return keyset

  # --- flow ----------------------------------------------------------------------------------------------------------

  async def authorization_request(self, *, sign_in_again: bool = False) -> AuthorizationRequest:
    """Build the redirect to the provider (authorization code flow, PKCE S256, state, nonce).

    Args:
      sign_in_again: The person has to sign in even if the provider still knows them (OpenID Connect Core §3.1.2.1). The
        provider must then state the time in `auth_time`, which the caller checks.

    Returns:
      The URL and the values to keep for the callback.

    Raises:
      OidcError: If the provider does not support PKCE S256.
    """
    metadata = await self.metadata()
    if metadata.code_challenge_methods_supported and 'S256' not in metadata.code_challenge_methods_supported:
      raise OidcError('provider_error', 'provider does not support PKCE S256')
    state, nonce, verifier = generate_token(43), generate_token(43), generate_token(64)
    query = {
      'response_type': 'code',
      'client_id': self.settings.client_id,
      'redirect_uri': self.settings.redirect_uri,
      'scope': ' '.join(self.settings.scopes),
      'state': state,
      'nonce': nonce,
      'code_challenge': create_s256_code_challenge(verifier),
      'code_challenge_method': 'S256',
    }
    if sign_in_again:
      query |= {'prompt': 'login', 'max_age': '0'}
    endpoint = str(metadata.authorization_endpoint)
    separator = '&' if urllib.parse.urlsplit(endpoint).query else '?'
    return AuthorizationRequest(url=endpoint + separator + urllib.parse.urlencode(query), state=state, nonce=nonce, code_verifier=verifier)

  async def exchange_code(self, code: str, *, code_verifier: str, nonce: str) -> OidcClaims:
    """Redeem the authorization code and validate the ID token (signature, iss, aud, azp, exp, iat, nonce).

    Args:
      code: The authorization code from the callback.
      code_verifier: The PKCE verifier of the request.
      nonce: The nonce of the request.

    Returns:
      The validated claims.

    Raises:
      OidcError: If the exchange or a validation fails.
    """
    metadata = await self.metadata()
    async with self._client() as client:
      request = client.post(
        str(metadata.token_endpoint),
        data={'grant_type': 'authorization_code', 'code': code, 'redirect_uri': self.settings.redirect_uri, 'code_verifier': code_verifier},
        auth=(str(self.settings.client_id), self.settings.secret()),
        headers={'Accept': 'application/json'},
      )
      tokens_data = self._json(await self._send(request, 'token'), 'token')
    try:
      tokens = TokenResponse.model_validate(tokens_data)
    except pydantic.ValidationError as exc:
      raise OidcError('provider_error', 'token: no id_token') from exc

    claims = await self._validate_id_token(tokens.id_token, nonce=nonce, issuer=metadata.issuer)
    incomplete = not claims.get('email') or self.settings.roles_claim not in claims
    if incomplete and tokens.access_token is not None and metadata.userinfo_endpoint is not None:
      claims = {**await self._userinfo(str(metadata.userinfo_endpoint), tokens.access_token, subject=claims['sub']), **claims}
    return self._to_claims(claims, metadata.issuer)

  async def _validate_id_token(self, id_token: str, *, nonce: str, issuer: str) -> dict[str, Any]:
    algorithms = list(self.settings.allowed_algorithms)
    try:
      token = jwt.decode(id_token, await self._keyset(), algorithms=algorithms)
    except JoseError:
      # the provider may have rotated its keys: fetch the key set once more
      try:
        token = jwt.decode(id_token, await self._keyset(refresh=True), algorithms=algorithms)
      except JoseError as exc:
        raise OidcError('invalid_token', f'id_token signature: {exc}') from exc
    claims = dict(token.claims)
    registry = JWTClaimsRegistry(
      leeway=CLOCK_LEEWAY_SECONDS,
      iss={'essential': True, 'value': issuer},
      sub={'essential': True},
      exp={'essential': True},
      iat={'essential': True},
      nonce={'essential': True, 'value': nonce},
    )
    try:
      registry.validate(claims)
    except JoseError as exc:
      raise OidcError('invalid_token', f'id_token claims: {exc}') from exc
    audience = claims.get('aud')
    audiences = [audience] if isinstance(audience, str) else list(audience or [])
    if self.settings.client_id not in audiences:
      raise OidcError('invalid_token', 'id_token audience does not contain our client_id')
    if len(audiences) > 1 and claims.get('azp') != self.settings.client_id:
      raise OidcError('invalid_token', 'id_token azp does not match our client_id')
    return claims

  async def _userinfo(self, endpoint: str, access_token: str, *, subject: str) -> dict[str, Any]:
    async with self._client() as client:
      request = client.get(endpoint, headers={'Authorization': f'Bearer {access_token}', 'Accept': 'application/json'})
      data = self._json(await self._send(request, 'userinfo'), 'userinfo')
    if data.get('sub') != subject:
      raise OidcError('invalid_token', 'userinfo subject does not match the id_token')
    return data

  def _to_claims(self, claims: dict[str, Any], issuer: str) -> OidcClaims:
    raw_groups = claims.get(self.settings.roles_claim, [])
    if isinstance(raw_groups, str):
      groups = [raw_groups]
    elif isinstance(raw_groups, list):
      groups = [str(item) for item in raw_groups if isinstance(item, str | int)]
    else:
      groups = []
    email = claims.get('email')
    verified = claims.get('email_verified')
    auth_time = claims.get('auth_time')
    return OidcClaims(
      issuer=issuer,
      subject=str(claims['sub']),
      email=email.strip().lower() if isinstance(email, str) and email.strip() else None,
      email_verified=verified is True or verified == 'true',
      name=str(claims['name'])[:200] if claims.get('name') else None,
      groups=groups[:MAX_GROUPS],
      auth_time=int(auth_time) if isinstance(auth_time, int | float) else None,
    )
