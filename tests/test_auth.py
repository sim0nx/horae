"""Tests for login, sessions, CSRF, throttling, restrictions and second factors."""

import asyncio
import datetime as dt
import time
import typing
from typing import Any

import fastapi
import httpx2
import pyotp
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.permissions import ALL_GLOBAL_PERMISSIONS, BuiltinRole
from backend.db.models import LoginThrottle, User, UserSession, UserStatus
from backend.settings import ServerSettings, Settings
from tests.conftest import ORIGIN, STRONG_PASSWORD, make_user
from tests.soft_authenticator import SoftAuthenticator

pytestmark = pytest.mark.anyio

COOKIE = '__Host-horae_session'
NEW_PASSWORD = 'Brand-New-Secret-77x'  # noqa: S105  # test-only password


async def login(client: httpx2.AsyncClient, email: str, password: str = STRONG_PASSWORD) -> httpx2.Response:
  return await client.post('/api/v1/auth/login', json={'email': email, 'password': password})


async def logged_in(client: httpx2.AsyncClient, email: str, password: str = STRONG_PASSWORD) -> dict[str, Any]:
  response = await login(client, email, password)
  assert response.status_code == 200, response.text
  return typing.cast('dict[str, Any]', response.json())


def csrf(token: str) -> dict[str, str]:
  return {'X-CSRF-Token': token}


def browser(app: fastapi.FastAPI) -> httpx2.AsyncClient:
  return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=ORIGIN)


async def throttle_row(db: AsyncSession, key: str) -> LoginThrottle | None:
  return await db.scalar(sa.select(LoginThrottle).where(LoginThrottle.key == key).execution_options(populate_existing=True))


@pytest.fixture
async def alice(db: AsyncSession) -> User:
  return await make_user(db, 'alice@example.org', BuiltinRole.ADMIN)


@pytest.fixture
async def bob(db: AsyncSession) -> User:
  return await make_user(db, 'bob@example.org', BuiltinRole.USER)


# --- password login and sessions ------------------------------------------------------------------------------------


@pytest.mark.usefixtures('alice')
async def test_login_sets_hardened_cookie_and_me_works(client: httpx2.AsyncClient) -> None:
  response = await login(client, 'ALICE@example.org')

  assert response.status_code == 200
  assert response.json()['status'] == 'ok'
  cookie = response.headers['set-cookie']
  assert cookie.startswith(f'{COOKIE}=')
  for flag in ('HttpOnly', 'Secure', 'SameSite=strict', 'Path=/'):
    assert flag in cookie
  assert 'Domain' not in cookie

  me = (await client.get('/api/v1/auth/me')).json()
  assert me['email'] == 'alice@example.org'
  assert me['permissions'] == sorted(ALL_GLOBAL_PERMISSIONS)
  assert me['csrf_token'] == response.json()['csrf_token']
  assert me['restriction'] is None


@pytest.mark.parametrize('case', ['unknown', 'wrong-password', 'blocked', 'no-password-login'])
async def test_failed_logins_look_identical(client: httpx2.AsyncClient, db: AsyncSession, case: str) -> None:
  user = await make_user(db, 'carol@example.org')
  if case == 'blocked':
    user.status = UserStatus.BLOCKED
  if case == 'no-password-login':
    user.allow_password = False
  await db.commit()
  email = 'nobody@example.org' if case == 'unknown' else 'carol@example.org'
  password = 'wrong' if case == 'wrong-password' else STRONG_PASSWORD

  response = await login(client, email, password)

  assert response.status_code == 401
  assert response.json() == {'type': 'about:blank', 'title': 'Invalid credentials', 'status': 401}
  assert 'set-cookie' not in response.headers


@pytest.mark.usefixtures('alice')
async def test_csrf_required_for_unsafe_methods(client: httpx2.AsyncClient) -> None:
  token = (await logged_in(client, 'alice@example.org'))['csrf_token']

  missing = await client.put('/api/v1/settings/security', json={'require_mfa': False})
  wrong = await client.put('/api/v1/settings/security', json={'require_mfa': False}, headers=csrf('nope'))
  ok = await client.put('/api/v1/settings/security', json={'require_mfa': False}, headers=csrf(token))

  assert (missing.status_code, wrong.status_code, ok.status_code) == (403, 403, 200)
  assert missing.json()['title'] == 'CSRF token missing or invalid'


@pytest.mark.usefixtures('alice')
async def test_logout_revokes_the_session(client: httpx2.AsyncClient) -> None:
  token = (await logged_in(client, 'alice@example.org'))['csrf_token']
  cookie = client.cookies.get(COOKIE)

  assert (await client.post('/api/v1/auth/logout', headers=csrf(token))).status_code == 204
  client.cookies.set(COOKIE, cookie or '')  # replaying the old cookie must not work
  assert (await client.get('/api/v1/auth/me')).status_code == 401


@pytest.mark.usefixtures('alice')
async def test_idle_and_absolute_timeouts(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  await logged_in(client, 'alice@example.org')
  user_session = (await db.scalars(sa.select(UserSession))).one()

  user_session.last_seen_at -= dt.timedelta(minutes=31)
  await db.commit()
  assert (await client.get('/api/v1/auth/me')).status_code == 401

  await logged_in(client, 'alice@example.org')
  await db.execute(sa.update(UserSession).values(expires_at=dt.datetime.now(dt.UTC) - dt.timedelta(seconds=1)))
  await db.commit()
  assert (await client.get('/api/v1/auth/me')).status_code == 401


@pytest.mark.usefixtures('alice')
async def test_blocking_a_user_ends_their_sessions(app: fastapi.FastAPI, client: httpx2.AsyncClient, bob: User) -> None:
  async with browser(app) as bob_client:
    await logged_in(bob_client, 'bob@example.org')
    token = (await logged_in(client, 'alice@example.org'))['csrf_token']

    assert (await client.post(f'/api/v1/users/{bob.id}/block', headers=csrf(token))).status_code == 200
    assert (await bob_client.get('/api/v1/auth/me')).status_code == 401


@pytest.mark.usefixtures('alice')
async def test_sessions_list_and_revoke(app: fastapi.FastAPI, client: httpx2.AsyncClient) -> None:
  async with browser(app) as other_browser:
    await logged_in(other_browser, 'alice@example.org')
    token = (await logged_in(client, 'alice@example.org'))['csrf_token']

    listed = (await client.get('/api/v1/me/sessions')).json()
    assert len(listed) == 2
    other = next(item for item in listed if not item['current'])
    assert (await client.delete(f'/api/v1/me/sessions/{other["id"]}', headers=csrf(token))).status_code == 204
    assert (await other_browser.get('/api/v1/auth/me')).status_code == 401
    assert (await client.get('/api/v1/auth/me')).status_code == 200


@pytest.mark.usefixtures('alice')
async def test_foreign_origin_is_refused(app: fastapi.FastAPI, settings: Settings) -> None:
  app.state.settings = settings.model_copy(update={'server': ServerSettings(allowed_origins=(ORIGIN,))})
  async with browser(app) as client:
    evil = await client.post('/api/v1/auth/login', json={'email': 'alice@example.org', 'password': STRONG_PASSWORD}, headers={'Origin': 'https://evil.example'})
    good = await client.post('/api/v1/auth/login', json={'email': 'alice@example.org', 'password': STRONG_PASSWORD}, headers={'Origin': ORIGIN})

  assert evil.status_code == 403
  assert good.status_code == 200


# --- throttling ------------------------------------------------------------------------------------------------------


@pytest.mark.usefixtures('alice')
async def test_progressive_delay_without_permanent_lockout(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  for _ in range(4):  # 3 free failures, the 4th starts a 1 s delay
    assert (await login(client, 'alice@example.org', 'wrong')).status_code == 401

  blocked = await login(client, 'alice@example.org')  # even the right password waits
  assert blocked.status_code == 429
  assert int(blocked.headers['Retry-After']) >= 1

  await db.execute(sa.update(LoginThrottle).values(blocked_until=None))  # time passes
  await db.commit()
  assert (await login(client, 'alice@example.org')).status_code == 200
  assert await throttle_row(db, 'acct:alice@example.org') is None  # success resets the account counter


@pytest.mark.usefixtures('alice')
async def test_parallel_attempts_cannot_slip_past_the_throttle(client: httpx2.AsyncClient) -> None:
  # each attempt is counted before the password is checked, so concurrent requests see each other.
  # 3 free failures + the one that starts the delay get a verdict; every other request is refused unchecked.
  responses = await asyncio.gather(*(login(client, 'alice@example.org', f'wrong-{index}') for index in range(10)))

  statuses = sorted(response.status_code for response in responses)
  assert statuses == [401] * 4 + [429] * 6


@pytest.mark.usefixtures('alice')
async def test_a_successful_login_refunds_its_ip_attempt(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  assert (await login(client, 'alice@example.org', 'wrong')).status_code == 401
  assert (await login(client, 'alice@example.org')).status_code == 200

  ip_row = (await db.scalars(sa.select(LoginThrottle).where(LoginThrottle.key.like('ip:%')).execution_options(populate_existing=True))).one()
  assert ip_row.failures == 1  # only the failure counts against the address
  assert await throttle_row(db, 'acct:alice@example.org') is None


# --- restrictions ----------------------------------------------------------------------------------------------------


@pytest.mark.usefixtures('alice')
async def test_admin_set_password_forces_a_change(app: fastapi.FastAPI, client: httpx2.AsyncClient, bob: User) -> None:
  token = (await logged_in(client, 'alice@example.org'))['csrf_token']
  assert (await client.post(f'/api/v1/users/{bob.id}/password', json={'password': 'Temporary-Pass-1234'}, headers=csrf(token))).status_code == 200

  async with browser(app) as bob_client:
    result = await logged_in(bob_client, 'bob@example.org', 'Temporary-Pass-1234')
    assert result['restriction'] == 'password_change'
    blocked = await bob_client.get('/api/v1/permissions')
    assert blocked.status_code == 403
    assert blocked.json()['restriction'] == 'password_change'

    headers = csrf(result['csrf_token'])
    same = await bob_client.put('/api/v1/me/password', json={'current_password': 'Temporary-Pass-1234', 'new_password': 'Temporary-Pass-1234'}, headers=headers)
    wrong = await bob_client.put('/api/v1/me/password', json={'current_password': 'nope', 'new_password': NEW_PASSWORD}, headers=headers)
    weak = await bob_client.put('/api/v1/me/password', json={'current_password': 'Temporary-Pass-1234', 'new_password': 'weak'}, headers=headers)
    changed = await bob_client.put('/api/v1/me/password', json={'current_password': 'Temporary-Pass-1234', 'new_password': NEW_PASSWORD}, headers=headers)
    assert (same.status_code, wrong.status_code, weak.status_code, changed.status_code) == (422, 403, 422, 204)
    assert 'set-cookie' in changed.headers  # session token rotated
    assert (await bob_client.get('/api/v1/permissions')).status_code == 200


@pytest.mark.usefixtures('bob')
async def test_password_change_ends_other_sessions(app: fastapi.FastAPI, client: httpx2.AsyncClient) -> None:
  async with browser(app) as other_browser:
    await logged_in(other_browser, 'bob@example.org')
    token = (await logged_in(client, 'bob@example.org'))['csrf_token']

    response = await client.put('/api/v1/me/password', json={'current_password': STRONG_PASSWORD, 'new_password': NEW_PASSWORD}, headers=csrf(token))

    assert response.status_code == 204
    assert (await other_browser.get('/api/v1/auth/me')).status_code == 401
    assert (await client.get('/api/v1/auth/me')).status_code == 200


# --- TOTP, recovery codes, enforcement -------------------------------------------------------------------------------


def _code(secret: str, *, offset: int = 0) -> str:
  return pyotp.TOTP(secret).at(time.time() + offset * 30)


async def enable_totp(client: httpx2.AsyncClient, token: str) -> tuple[str, list[str]]:
  started = (await client.post('/api/v1/me/totp', json={'password': STRONG_PASSWORD}, headers=csrf(token))).json()
  assert started['otpauth_uri'].startswith('otpauth://totp/horae:')
  assert (await client.post('/api/v1/me/totp/confirm', json={'code': '000000'}, headers=csrf(token))).status_code == 422
  confirmed = await client.post('/api/v1/me/totp/confirm', json={'code': _code(started['secret'], offset=-1)}, headers=csrf(token))
  assert confirmed.status_code == 200, confirmed.text
  return str(started['secret']), [str(code) for code in confirmed.json()['recovery_codes']]


@pytest.mark.usefixtures('alice', 'bob')
async def test_global_mfa_enforcement_and_totp_login(app: fastapi.FastAPI, client: httpx2.AsyncClient) -> None:
  token = (await logged_in(client, 'alice@example.org'))['csrf_token']
  assert (await client.put('/api/v1/settings/security', json={'require_mfa': True}, headers=csrf(token))).status_code == 200

  async with browser(app) as bob_client:
    result = await logged_in(bob_client, 'bob@example.org')
    assert result['restriction'] == 'mfa_enrollment'
    assert (await bob_client.get('/api/v1/permissions')).status_code == 403

    secret, recovery_codes = await enable_totp(bob_client, result['csrf_token'])
    assert len(recovery_codes) == 10
    assert (await bob_client.get('/api/v1/permissions')).status_code == 200

    # removing the only factor while MFA is required is refused
    removal = await bob_client.request('DELETE', '/api/v1/me/totp', json={'password': STRONG_PASSWORD}, headers=csrf(result['csrf_token']))
    assert removal.status_code == 409

    await bob_client.post('/api/v1/auth/logout', headers=csrf(result['csrf_token']))
    step1 = await logged_in(bob_client, 'bob@example.org')
    assert step1['status'] == 'mfa_required'
    assert step1['mfa_methods'] == ['totp', 'recovery']
    assert (await bob_client.get('/api/v1/auth/me')).status_code == 401  # half-logged-in is not logged in

    bad = await bob_client.post('/api/v1/auth/mfa/totp', json={'code': '123456'}, headers=csrf(step1['csrf_token']))
    assert bad.status_code == 401
    code = _code(secret)
    step2 = await bob_client.post('/api/v1/auth/mfa/totp', json={'code': code}, headers=csrf(step1['csrf_token']))
    assert step2.status_code == 200, step2.text
    assert step2.json()['csrf_token'] != step1['csrf_token']  # new session token and CSRF token
    assert (await bob_client.get('/api/v1/permissions')).status_code == 200

    # the same code cannot be replayed in another login
    await bob_client.post('/api/v1/auth/logout', headers=csrf(step2.json()['csrf_token']))
    again = await logged_in(bob_client, 'bob@example.org')
    replay = await bob_client.post('/api/v1/auth/mfa/totp', json={'code': code}, headers=csrf(again['csrf_token']))
    assert replay.status_code == 401

    # a recovery code works exactly once
    used = await bob_client.post('/api/v1/auth/mfa/recovery', json={'code': recovery_codes[0].upper()}, headers=csrf(again['csrf_token']))
    assert used.status_code == 200
    await bob_client.post('/api/v1/auth/logout', headers=csrf(used.json()['csrf_token']))
    third = await logged_in(bob_client, 'bob@example.org')
    reuse = await bob_client.post('/api/v1/auth/mfa/recovery', json={'code': recovery_codes[0]}, headers=csrf(third['csrf_token']))
    assert reuse.status_code == 401


@pytest.mark.usefixtures('bob')
async def test_mfa_step_needs_csrf_and_pending_session(client: httpx2.AsyncClient) -> None:
  token = (await logged_in(client, 'bob@example.org'))['csrf_token']
  secret, _codes = await enable_totp(client, token)
  await client.post('/api/v1/auth/logout', headers=csrf(token))
  step1 = await logged_in(client, 'bob@example.org')

  no_csrf = await client.post('/api/v1/auth/mfa/totp', json={'code': _code(secret)})
  assert no_csrf.status_code == 403
  client.cookies.clear()
  no_session = await client.post('/api/v1/auth/mfa/totp', json={'code': _code(secret)}, headers=csrf(step1['csrf_token']))
  assert no_session.status_code == 401


@pytest.mark.parametrize('path', ['/api/v1/me/totp', '/api/v1/me/webauthn/register/options'])
@pytest.mark.parametrize('password', [None, 'wrong password'])
@pytest.mark.usefixtures('bob')
async def test_adding_a_second_factor_needs_the_password(client: httpx2.AsyncClient, path: str, password: str | None) -> None:
  # a stolen session must not be able to enrol a factor of its own
  token = (await logged_in(client, 'bob@example.org'))['csrf_token']

  response = await client.post(path, json={'password': password}, headers=csrf(token))

  assert response.status_code == 403, response.text
  assert response.json()['title'].startswith('Re-authentication')


@pytest.mark.usefixtures('bob')
async def test_secret_is_stored_encrypted(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  token = (await logged_in(client, 'bob@example.org'))['csrf_token']
  secret, _codes = await enable_totp(client, token)

  stored = (await db.execute(sa.text('SELECT secret_encrypted FROM totp_credential'))).scalar_one()
  assert secret not in stored
  assert stored.startswith('pyt1:')


@pytest.mark.usefixtures('bob')
async def test_recovery_code_regeneration_needs_password(client: httpx2.AsyncClient) -> None:
  token = (await logged_in(client, 'bob@example.org'))['csrf_token']
  await enable_totp(client, token)

  wrong = await client.post('/api/v1/me/recovery-codes', json={'password': 'nope'}, headers=csrf(token))
  ok = await client.post('/api/v1/me/recovery-codes', json={'password': STRONG_PASSWORD}, headers=csrf(token))

  assert wrong.status_code == 403
  assert ok.status_code == 200
  assert len(set(ok.json()['codes'])) == 10


# --- WebAuthn --------------------------------------------------------------------------------------------------------


async def register_key(client: httpx2.AsyncClient, token: str, authenticator: SoftAuthenticator) -> dict[str, Any]:
  options = (await client.post('/api/v1/me/webauthn/register/options', json={'password': STRONG_PASSWORD}, headers=csrf(token))).json()
  assert options['rp']['id'] == 'testserver'
  response = await client.post(
    '/api/v1/me/webauthn/register/verify', json={'name': 'YubiKey', 'credential': authenticator.register(options)}, headers=csrf(token)
  )
  assert response.status_code == 201, response.text
  return typing.cast('dict[str, Any]', response.json())


@pytest.mark.usefixtures('bob')
async def test_webauthn_register_and_login(client: httpx2.AsyncClient) -> None:
  authenticator = SoftAuthenticator('testserver', ORIGIN)
  token = (await logged_in(client, 'bob@example.org'))['csrf_token']
  key = await register_key(client, token, authenticator)
  assert [item['name'] for item in (await client.get('/api/v1/me/webauthn')).json()] == ['YubiKey']
  await client.post('/api/v1/auth/logout', headers=csrf(token))

  step1 = await logged_in(client, 'bob@example.org')
  assert step1['mfa_methods'] == ['webauthn']
  options = (await client.post('/api/v1/auth/mfa/webauthn/options', headers=csrf(step1['csrf_token']))).json()
  step2 = await client.post('/api/v1/auth/mfa/webauthn/verify', json={'credential': authenticator.assertion(options)}, headers=csrf(step1['csrf_token']))
  assert step2.status_code == 200, step2.text

  new_token = step2.json()['csrf_token']
  removal = await client.request('DELETE', f'/api/v1/me/webauthn/{key["id"]}', json={'password': STRONG_PASSWORD}, headers=csrf(new_token))
  assert removal.status_code == 204


@pytest.mark.parametrize('attack', ['wrong-origin', 'replayed-challenge', 'sign-count-regression'])
@pytest.mark.usefixtures('bob')
async def test_webauthn_rejects_attacks(client: httpx2.AsyncClient, attack: str) -> None:
  authenticator = SoftAuthenticator('testserver', ORIGIN)
  token = (await logged_in(client, 'bob@example.org'))['csrf_token']
  await register_key(client, token, authenticator)
  await client.post('/api/v1/auth/logout', headers=csrf(token))

  if attack == 'sign-count-regression':
    step = await logged_in(client, 'bob@example.org')
    options = (await client.post('/api/v1/auth/mfa/webauthn/options', headers=csrf(step['csrf_token']))).json()
    ok = await client.post(
      '/api/v1/auth/mfa/webauthn/verify', json={'credential': authenticator.assertion(options, sign_count=10)}, headers=csrf(step['csrf_token'])
    )
    assert ok.status_code == 200
    await client.post('/api/v1/auth/logout', headers=csrf(ok.json()['csrf_token']))

  step1 = await logged_in(client, 'bob@example.org')
  options = (await client.post('/api/v1/auth/mfa/webauthn/options', headers=csrf(step1['csrf_token']))).json()
  if attack == 'wrong-origin':
    credential = authenticator.assertion(options, origin='https://evil.example')
  elif attack == 'replayed-challenge':
    first = await client.post(
      '/api/v1/auth/mfa/webauthn/verify', json={'credential': authenticator.assertion({'challenge': 'AAAA'})}, headers=csrf(step1['csrf_token'])
    )
    assert first.status_code == 401
    # any attempt burns the challenge: even the genuine answer to it is refused afterwards
    credential = authenticator.assertion(options)
  else:
    credential = authenticator.assertion(options, sign_count=5)  # lower than the stored 10: a cloned key

  response = await client.post('/api/v1/auth/mfa/webauthn/verify', json={'credential': credential}, headers=csrf(step1['csrf_token']))
  assert response.status_code == 401


@pytest.mark.usefixtures('bob')
async def test_webauthn_retry_needs_new_options(client: httpx2.AsyncClient) -> None:
  authenticator = SoftAuthenticator('testserver', ORIGIN)
  token = (await logged_in(client, 'bob@example.org'))['csrf_token']
  await register_key(client, token, authenticator)
  await client.post('/api/v1/auth/logout', headers=csrf(token))

  step1 = await logged_in(client, 'bob@example.org')
  headers = csrf(step1['csrf_token'])
  await client.post('/api/v1/auth/mfa/webauthn/options', headers=headers)
  failed = await client.post('/api/v1/auth/mfa/webauthn/verify', json={'credential': authenticator.assertion({'challenge': 'AAAA'})}, headers=headers)
  options = (await client.post('/api/v1/auth/mfa/webauthn/options', headers=headers)).json()
  retry = await client.post('/api/v1/auth/mfa/webauthn/verify', json={'credential': authenticator.assertion(options)}, headers=headers)

  assert (failed.status_code, retry.status_code) == (401, 200)


@pytest.mark.usefixtures('bob')
async def test_webauthn_not_configured(app: fastapi.FastAPI, settings: Settings, client: httpx2.AsyncClient) -> None:
  app.state.settings = settings.model_copy(update={'webauthn': settings.webauthn.model_copy(update={'rp_id': None})})
  token = (await logged_in(client, 'bob@example.org'))['csrf_token']

  assert (await client.post('/api/v1/me/webauthn/register/options', json={'password': STRONG_PASSWORD}, headers=csrf(token))).status_code == 503


@pytest.mark.parametrize(
  ('server', 'origin', 'status'),
  [
    ({}, ORIGIN, 200),  # nothing configured: same origin only
    ({}, 'https://evil.example', 403),
    ({}, 'null', 403),
    ({'public_url': 'https://dav.example.org/'}, 'https://dav.example.org', 200),
    ({'public_url': 'https://dav.example.org/'}, ORIGIN, 403),
    ({'allowed_origins': ('https://a.example', 'https://b.example')}, 'https://b.example', 200),
  ],
)
@pytest.mark.usefixtures('alice')
async def test_origin_check_defaults(app: fastapi.FastAPI, settings: Settings, server: dict[str, Any], origin: str, status: int) -> None:
  app.state.settings = settings.model_copy(update={'server': ServerSettings(**server)})
  async with browser(app) as client:
    response = await client.post('/api/v1/auth/login', json={'email': 'alice@example.org', 'password': STRONG_PASSWORD}, headers={'Origin': origin})

  assert response.status_code == status
