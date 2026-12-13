"""Confirming who sits at the browser before changes that outlast the session."""

import datetime as dt
import time
import urllib.parse
from typing import Any

import fastapi
import httpx2
import pyotp
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.oidc import OidcClient
from backend.auth.permissions import BuiltinRole
from backend.db.base import utcnow
from backend.db.models import ApiKey, LoginThrottle, User, UserSession
from backend.settings import Settings
from tests.conftest import ORIGIN, STRONG_PASSWORD, make_user
from tests.fake_idp import FakeProvider
from tests.soft_authenticator import SoftAuthenticator
from tests.test_auth import browser, confirm, csrf, enable_totp, logged_in, register_key
from tests.test_oidc import claims_for, error_of, oidc_settings, sso

pytestmark = pytest.mark.anyio

KEY = {'name': 'phone', 'expires_in_days': 30}
SENSITIVE = (
  ('POST', '/me/api-keys', KEY),
  ('PUT', '/me/password', {'new_password': 'Brand-New-Secret-77x'}),
  ('POST', '/me/totp', None),
  ('DELETE', '/me/totp', None),
  ('POST', '/me/recovery-codes', None),
  ('POST', '/me/webauthn/register/options', None),
  ('DELETE', '/me/webauthn/00000000-0000-0000-0000-000000000000', None),
  ('POST', '/me/oidc/link', None),
  ('POST', '/service-accounts/00000000-0000-0000-0000-000000000000/api-keys', KEY),
)


@pytest.fixture
async def bob(db: AsyncSession) -> User:
  return await make_user(db, 'bob@example.org', BuiltinRole.ADMIN)


async def allowed(client: httpx2.AsyncClient, token: str) -> bool:
  response = await client.post('/api/v1/me/api-keys', json=KEY, headers=csrf(token))
  assert response.status_code in {201, 403}, response.text
  return response.status_code == 201


@pytest.mark.usefixtures('bob')
async def test_a_stolen_session_is_not_enough(client: httpx2.AsyncClient) -> None:
  token = (await logged_in(client, 'bob@example.org'))['csrf_token']
  for method, path, body in SENSITIVE:
    response = await client.request(method, f'/api/v1{path}', json=body, headers=csrf(token))
    assert (response.status_code, response.json().get('confirmation')) == (403, ['password']), path

  wrong = await client.post('/api/v1/me/confirmation/password', json={'password': 'guessed'}, headers=csrf(token))
  assert wrong.status_code == 403
  assert not await allowed(client, token)
  assert (await client.post('/api/v1/me/confirmation/totp', json={'code': '123456'}, headers=csrf(token))).status_code == 409


async def test_a_confirmation_ends_and_belongs_to_one_session(app: fastapi.FastAPI, client: httpx2.AsyncClient, bob: User, db: AsyncSession) -> None:
  token = (await logged_in(client, 'bob@example.org'))['csrf_token']
  await confirm(client, token)
  assert await allowed(client, token)
  async with browser(app) as other:
    assert not await allowed(other, (await logged_in(other, 'bob@example.org'))['csrf_token'])

  await db.execute(sa.update(UserSession).where(UserSession.user_id == bob.id).values(confirmed_at=utcnow() - dt.timedelta(minutes=6)))
  await db.commit()
  assert not await allowed(client, token)


@pytest.mark.usefixtures('bob')
async def test_guessing_is_slowed_down(client: httpx2.AsyncClient) -> None:
  token = (await logged_in(client, 'bob@example.org'))['csrf_token']
  found = [(await client.post('/api/v1/me/confirmation/password', json={'password': 'x'}, headers=csrf(token))).status_code for _ in range(8)]
  assert found[0] == 403
  assert found[-1] == 429


@pytest.mark.usefixtures('bob')
async def test_a_wrong_proof_also_counts_against_the_address(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  # a stolen session must not be able to exhaust the second factors of the account from one address unnoticed
  token = (await logged_in(client, 'bob@example.org'))['csrf_token']
  assert (await client.post('/api/v1/me/confirmation/password', json={'password': 'guessed'}, headers=csrf(token))).status_code == 403

  addresses = (await db.scalars(sa.select(LoginThrottle).where(LoginThrottle.key.like('ip:%')).execution_options(populate_existing=True))).all()
  assert [row.failures for row in addresses] == [1]  # the sign-in refunded its attempt; only the wrong proof remains


async def test_a_stolen_session_cannot_lock_out_the_owner(app: fastapi.FastAPI, client: httpx2.AsyncClient, bob: User, db: AsyncSession) -> None:
  # wrong proofs count in a bucket of their own session: the second factor at sign-in and the owner's other
  # sessions (e.g. to change the password after noticing the theft) stay usable
  token = (await logged_in(client, 'bob@example.org'))['csrf_token']
  found = [(await client.post('/api/v1/me/confirmation/password', json={'password': 'x'}, headers=csrf(token))).status_code for _ in range(8)]
  assert found[-1] == 429

  assert await db.scalar(sa.select(LoginThrottle).where(LoginThrottle.key == f'mfa:{bob.id}')) is None
  async with browser(app) as other:
    await confirm(other, (await logged_in(other, 'bob@example.org'))['csrf_token'])


@pytest.mark.usefixtures('bob')
async def test_with_a_code(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  token = (await logged_in(client, 'bob@example.org'))['csrf_token']
  secret, _codes = await enable_totp(client, token)
  await db.execute(sa.update(UserSession).values(confirmed_at=None))
  await db.commit()
  state = (await client.get('/api/v1/me/confirmation')).json()
  assert state == {'confirmed': False, 'methods': ['password', 'totp']}

  code = {'code': pyotp.TOTP(secret).at(time.time())}
  assert (await client.post('/api/v1/me/confirmation/totp', json=code, headers=csrf(token))).status_code == 204
  assert await allowed(client, token)
  assert (await client.post('/api/v1/me/confirmation/totp', json=code, headers=csrf(token))).status_code == 403  # each code works once


@pytest.mark.usefixtures('bob')
async def test_with_a_security_key(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  authenticator = SoftAuthenticator('testserver', ORIGIN)
  token = (await logged_in(client, 'bob@example.org'))['csrf_token']
  await register_key(client, token, authenticator)
  await db.execute(sa.update(UserSession).values(confirmed_at=None))
  await db.commit()

  options = (await client.post('/api/v1/me/confirmation/webauthn/options', headers=csrf(token))).json()
  proof = {'credential': authenticator.assertion(options)}
  assert (await client.post('/api/v1/me/confirmation/webauthn/verify', json=proof, headers=csrf(token))).status_code == 204
  assert await allowed(client, token)
  assert (await client.post('/api/v1/me/confirmation/webauthn/verify', json=proof, headers=csrf(token))).status_code == 403  # nor does a challenge


@pytest.fixture
def provider(app: fastapi.FastAPI, settings: Settings) -> FakeProvider:
  fake = FakeProvider()
  app.state.settings = settings.model_copy(update={'oidc': oidc_settings(auto_activate=True)})
  app.state.oidc = OidcClient(app.state.settings.oidc, transport=httpx2.MockTransport(fake.handle))
  return fake


@pytest.mark.parametrize(
  ('subject', 'auth_time', 'error'),
  [('solo', 0, None), ('solo', -3600, 'not_fresh'), ('solo', None, 'not_fresh'), ('somebody', 0, 'other_account')],
)
async def test_by_signing_in_at_the_provider_again(
  client: httpx2.AsyncClient, provider: FakeProvider, subject: str, auth_time: int | None, error: str | None
) -> None:
  await sso(client, provider, claims_for('solo', 'solo@example.org'))
  me = (await client.get('/api/v1/auth/me')).json()
  token = me['csrf_token']
  assert not await allowed(client, token)
  assert (await client.get('/api/v1/me/confirmation')).json()['methods'] == ['oidc']

  location = (await client.post('/api/v1/me/confirmation/oidc', headers=csrf(token))).json()['url']
  query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(location).query))
  assert (query['prompt'], query['max_age']) == ('login', '0')
  claims: dict[str, Any] = claims_for(subject, 'solo@example.org')
  if auth_time is not None:
    claims['auth_time'] = int(time.time()) + auth_time
  done = await client.get('/api/v1/auth/oidc/callback', params={'code': provider.authorize(location, claims), 'state': query['state']})

  assert error_of(done) == error
  assert await allowed(client, token) is (error is None)
  if error is None:
    assert done.headers['location'] == '/?confirmed=1'


@pytest.mark.parametrize('revoke', [False, True])
async def test_a_password_reset_can_revoke_app_passwords(
  app: fastapi.FastAPI, client: httpx2.AsyncClient, bob: User, db: AsyncSession, *, revoke: bool
) -> None:
  async with browser(app) as theirs:
    token = (await logged_in(theirs, 'bob@example.org'))['csrf_token']
    await confirm(theirs, token)
    assert await allowed(theirs, token)
  await make_user(db, 'root@example.org', BuiltinRole.ADMIN)
  root = (await logged_in(client, 'root@example.org'))['csrf_token']
  body = {'password': f'{STRONG_PASSWORD}-2', 'revoke_api_keys': revoke}
  assert (await client.post(f'/api/v1/users/{bob.id}/password', json=body, headers=csrf(root))).status_code == 200
  assert [key.revoked_at is not None for key in (await db.scalars(sa.select(ApiKey))).all()] == [revoke]
