"""Tests for API keys (Bearer and HTTP Basic) and service accounts."""

import base64
import datetime as dt
import uuid
from typing import Any

import fastapi
import httpx2
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth import api_keys
from backend.auth.permissions import BuiltinRole, GlobalPermission
from backend.auth.principal import Principal
from backend.db.models import ApiKey, ServiceAccount, User, UserStatus
from backend.services import users as user_service
from backend.settings import ApiKeySettings, Settings
from tests.conftest import STRONG_PASSWORD, make_key, make_user
from tests.test_auth import browser, confirm, csrf, logged_in

pytestmark = pytest.mark.anyio


def bearer(token: str) -> dict[str, str]:
  return {'Authorization': f'Bearer {token}'}


def basic(token: str, username: str = '__token__') -> dict[str, str]:
  return {'Authorization': 'Basic ' + base64.b64encode(f'{username}:{token}'.encode()).decode()}


@pytest.fixture
async def admin_session(client: httpx2.AsyncClient, db: AsyncSession) -> str:
  await make_user(db, 'admin@example.org', BuiltinRole.ADMIN)
  return str((await logged_in(client, 'admin@example.org'))['csrf_token'])


async def create_key(client: httpx2.AsyncClient, token: str, **body: Any) -> httpx2.Response:
  await confirm(client, token)
  return await client.post('/api/v1/me/api-keys', json={'name': 'ci', 'expires_in_days': 30} | body, headers=csrf(token))


@pytest.fixture
def anonymous(app: fastapi.FastAPI) -> httpx2.AsyncClient:
  return browser(app)


async def fresh(db: AsyncSession, model: type[Any], *where: Any) -> Any:
  return (await db.scalars(sa.select(model).where(*where).execution_options(populate_existing=True))).one()


# --- token format ----------------------------------------------------------------------------------------------------


def test_token_format_roundtrip() -> None:
  new_key = api_keys.generate()

  assert new_key.token.startswith(f'hor_{new_key.key_id}_')
  parsed = api_keys.parse(new_key.token)
  assert parsed is not None
  assert parsed[0] == new_key.key_id
  assert api_keys.secret_matches(parsed[1], new_key.secret_hash)
  assert not api_keys.secret_matches(parsed[1], None)
  assert len({api_keys.generate().token for _ in range(50)}) == 50


@pytest.mark.parametrize('token', ['', 'hor_short_x', 'xyz_abcdefghijkl_' + 'a' * 43, 'hor_abcdefghijkl_' + 'a' * 43 + '!', 'hor_abcdefghijk!_' + 'a' * 43])
def test_parse_rejects_malformed(token: str) -> None:
  assert api_keys.parse(token) is None


# --- own keys --------------------------------------------------------------------------------------------------------


async def test_create_and_use_own_key(client: httpx2.AsyncClient, anonymous: httpx2.AsyncClient, admin_session: str, db: AsyncSession) -> None:
  created = await create_key(client, admin_session)
  assert created.status_code == 201
  token = created.json()['token']
  assert created.json()['key_id'] in token

  listed = (await client.get('/api/v1/me/api-keys')).json()
  assert len(listed) == 1
  assert 'token' not in listed[0]
  parsed = api_keys.parse(token)
  assert parsed is not None
  stored = await fresh(db, ApiKey)
  assert parsed[1] not in stored.secret_hash

  async with anonymous:
    assert (await anonymous.get('/api/v1/users', headers=bearer(token))).status_code == 200
    # calendar clients send the key as the password of HTTP Basic, with any username
    assert (await anonymous.get('/api/v1/users', headers=basic(token))).status_code == 200
    assert (await anonymous.get('/api/v1/users', headers=basic(token, username=''))).status_code == 200
    # no CSRF token needed: browsers never attach API keys on their own
    assert (await anonymous.put('/api/v1/settings/security', json={'require_mfa': False}, headers=bearer(token))).status_code == 200
    me = (await anonymous.get('/api/v1/auth/me', headers=bearer(token))).json()
    assert me['email'] == 'admin@example.org'

  stored = await fresh(db, ApiKey)
  assert stored.last_used_at is not None
  assert stored.last_used_ip is not None


async def test_account_passwords_are_refused_over_basic_auth(anonymous: httpx2.AsyncClient, admin_session: str) -> None:
  assert admin_session
  async with anonymous:
    response = await anonymous.get('/api/v1/users', headers=basic('Correct-Horse-Battery-9', username='admin@example.org'))

  assert response.status_code == 401
  assert response.json()['title'] == 'Invalid API key'


async def test_key_cannot_manage_credentials_or_self_service(client: httpx2.AsyncClient, anonymous: httpx2.AsyncClient, admin_session: str) -> None:
  token = (await create_key(client, admin_session)).json()['token']

  async with anonymous:
    for method, path, body in [
      ('POST', '/api/v1/me/api-keys', {'name': 'x', 'expires_in_days': 1}),
      ('GET', '/api/v1/me/sessions', None),
      ('PUT', '/api/v1/me/password', {'new_password': 'y'}),
      ('POST', '/api/v1/me/totp', None),
    ]:
      response = await anonymous.request(method, path, json=body, headers=bearer(token))
      assert response.status_code == 403, (path, response.text)
      assert response.json()['title'] == 'Not allowed with an API key'


@pytest.mark.parametrize('broken', ['unknown', 'revoked', 'expired', 'owner-blocked', 'garbage', 'empty-basic'])
@pytest.mark.usefixtures('admin_session')
async def test_invalid_keys_are_rejected(app: fastapi.FastAPI, anonymous: httpx2.AsyncClient, db: AsyncSession, broken: str) -> None:
  await make_user(db, 'bob@example.org', BuiltinRole.USER)
  async with browser(app) as bob:
    bob_csrf = (await logged_in(bob, 'bob@example.org'))['csrf_token']
    created = (await create_key(bob, bob_csrf)).json()
  headers = bearer(created['token'])
  if broken == 'unknown':
    headers = bearer(api_keys.generate().token)
  elif broken == 'revoked':
    await db.execute(sa.update(ApiKey).values(revoked_at=dt.datetime.now(dt.UTC)))
  elif broken == 'expired':
    await db.execute(sa.update(ApiKey).values(expires_at=dt.datetime.now(dt.UTC) - dt.timedelta(seconds=1)))
  elif broken == 'owner-blocked':
    await db.execute(sa.update(User).where(User.email == 'bob@example.org').values(status=UserStatus.BLOCKED))
  elif broken == 'garbage':
    headers = bearer('not-a-key')
  else:
    headers = {'Authorization': 'Basic !!!'}
  await db.commit()

  async with anonymous:
    response = await anonymous.get('/api/v1/permissions', headers=headers)

  assert response.status_code == 401
  assert response.json()['title'] == 'Invalid API key'


async def test_failed_keys_are_throttled_per_ip(anonymous: httpx2.AsyncClient) -> None:
  async with anonymous:
    statuses = [(await anonymous.get('/api/v1/permissions', headers=bearer(api_keys.generate().token))).status_code for _ in range(14)]

  assert statuses[:12] == [401] * 12  # 3 free failures x 4 for IP keys
  assert 429 in statuses[12:]


async def test_a_valid_key_is_not_refused_by_failures_of_the_same_address(anonymous: httpx2.AsyncClient, db: AsyncSession) -> None:
  # one device with an old key must not lock out the valid keys behind the same address
  user = await make_user(db, 'carol@example.org', BuiltinRole.USER)
  token = await make_key(db, user)

  async with anonymous:
    statuses = [(await anonymous.get('/api/v1/permissions', headers=bearer(api_keys.generate().token))).status_code for _ in range(13)]
    good = await anonymous.get('/api/v1/permissions', headers=bearer(token))

  assert statuses == [401] * 13  # the free allowance of the address, then the delay the last failure starts
  assert good.status_code == 200


async def test_failed_keys_do_not_delay_signing_in_from_the_same_address(client: httpx2.AsyncClient, anonymous: httpx2.AsyncClient, db: AsyncSession) -> None:
  await make_user(db, 'carol@example.org')
  async with anonymous:
    statuses = [(await anonymous.get('/api/v1/permissions', headers=bearer(api_keys.generate().token))).status_code for _ in range(14)]
  assert 429 in statuses

  assert (await client.post('/api/v1/auth/login', json={'email': 'carol@example.org', 'password': STRONG_PASSWORD})).status_code == 200


async def test_key_permissions_narrow_the_owner(client: httpx2.AsyncClient, anonymous: httpx2.AsyncClient, admin_session: str) -> None:
  narrow = (await create_key(client, admin_session, permissions=['audit.read'])).json()

  async with anonymous:
    me = (await anonymous.get('/api/v1/auth/me', headers=bearer(narrow['token']))).json()
    assert me['permissions'] == ['audit.read']
    assert (await anonymous.get('/api/v1/users', headers=bearer(narrow['token']))).status_code == 403


async def test_key_permissions_cannot_exceed_owner(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  await make_user(db, 'bob@example.org', BuiltinRole.USER)
  token = (await logged_in(client, 'bob@example.org'))['csrf_token']

  assert (await create_key(client, token, permissions=['user.manage'])).status_code == 403


async def test_owner_losing_permissions_limits_existing_keys(
  app: fastapi.FastAPI, client: httpx2.AsyncClient, anonymous: httpx2.AsyncClient, admin_session: str, db: AsyncSession
) -> None:
  carol = await make_user(db, 'carol@example.org', BuiltinRole.ADMIN)
  async with browser(app) as carol_client:
    carol_csrf = (await logged_in(carol_client, 'carol@example.org'))['csrf_token']
    key = (await create_key(carol_client, carol_csrf)).json()['token']
  user_role = (await user_service.builtin_role(db, BuiltinRole.USER)).id
  assert (await client.patch(f'/api/v1/users/{carol.id}', json={'role_ids': [str(user_role)]}, headers=csrf(admin_session))).status_code == 200

  async with anonymous:
    assert (await anonymous.get('/api/v1/users', headers=bearer(key))).status_code == 403


@pytest.mark.parametrize(
  ('allow_non_expiring', 'max_days', 'days', 'status'),
  [
    (True, 365, None, 201),  # default: keys may be non-expiring
    (True, 365, 366, 422),  # expiring keys are still capped
    (True, 365, 365, 201),
    (False, 365, None, 422),  # operator forbids non-expiring keys
    (False, None, 5000, 422),  # the request model allows at most 3650 days
    (False, None, 3650, 201),  # no cap
  ],
)
async def test_expiry_policy(
  app: fastapi.FastAPI,
  settings: Settings,
  client: httpx2.AsyncClient,
  admin_session: str,
  *,
  allow_non_expiring: bool,
  max_days: int | None,
  days: int | None,
  status: int,
) -> None:
  app.state.settings = settings.model_copy(update={'api_keys': ApiKeySettings(allow_non_expiring=allow_non_expiring, max_lifetime_days=max_days)})

  response = await create_key(client, admin_session, expires_in_days=days)

  assert response.status_code == status, response.text
  if status == 201 and days is None:
    assert response.json()['expires_at'] is None
  policy = (await client.get('/api/v1/me/api-keys/policy')).json()
  assert policy == {'allow_non_expiring': allow_non_expiring, 'max_lifetime_days': max_days}


async def test_non_expiring_service_account_key(client: httpx2.AsyncClient, anonymous: httpx2.AsyncClient, admin_session: str) -> None:
  account_id = (await client.post('/api/v1/service-accounts', json={'name': 'ci'}, headers=csrf(admin_session))).json()['id']

  await confirm(client, admin_session)
  created = await client.post(f'/api/v1/service-accounts/{account_id}/api-keys', json={'name': 'forever'}, headers=csrf(admin_session))

  assert created.status_code == 201
  assert created.json()['expires_at'] is None
  async with anonymous:
    assert (await anonymous.get('/api/v1/permissions', headers=bearer(created.json()['token']))).status_code == 200


async def test_revoke_own_key(client: httpx2.AsyncClient, anonymous: httpx2.AsyncClient, admin_session: str) -> None:
  created = (await create_key(client, admin_session)).json()

  assert (await client.delete(f'/api/v1/me/api-keys/{created["id"]}', headers=csrf(admin_session))).status_code == 204
  async with anonymous:
    assert (await anonymous.get('/api/v1/permissions', headers=bearer(created['token']))).status_code == 401


@pytest.mark.usefixtures('admin_session')
async def test_keys_of_restricted_users_are_restricted(app: fastapi.FastAPI, anonymous: httpx2.AsyncClient, db: AsyncSession) -> None:
  bob = await make_user(db, 'bob@example.org', BuiltinRole.USER)
  async with browser(app) as bob_client:
    bob_csrf = (await logged_in(bob_client, 'bob@example.org'))['csrf_token']
    key = (await create_key(bob_client, bob_csrf)).json()['token']
  await db.execute(sa.update(User).where(User.id == bob.id).values(must_change_password=True))
  await db.commit()

  async with anonymous:
    response = await anonymous.get('/api/v1/permissions', headers=bearer(key))

  assert response.status_code == 403
  assert response.json()['restriction'] == 'password_change'


async def test_admin_lists_and_revokes_user_keys_but_managers_cannot_touch_admins(
  app: fastapi.FastAPI, client: httpx2.AsyncClient, admin_session: str, db: AsyncSession
) -> None:
  admin = await user_service.find_user_by_email(db, 'admin@example.org')
  assert admin is not None
  own = (await create_key(client, admin_session)).json()
  listed = (await client.get(f'/api/v1/users/{admin.id}/api-keys')).json()
  assert [item['id'] for item in listed] == [own['id']]

  principal = Principal.for_user(admin.id, admin.email, admin.global_permissions)
  await user_service.create_role(db, principal, name='managers', description='', permissions={GlobalPermission.USER_MANAGE})
  await db.commit()
  await make_user(db, 'manager@example.org', 'managers')
  async with browser(app) as manager:
    manager_csrf = (await logged_in(manager, 'manager@example.org'))['csrf_token']
    assert (await manager.get(f'/api/v1/users/{admin.id}/api-keys')).status_code == 403  # reading the keys of a more privileged user
    denied = await manager.delete(f'/api/v1/users/{admin.id}/api-keys/{own["id"]}', headers=csrf(manager_csrf))
  assert denied.status_code == 403

  assert (await client.delete(f'/api/v1/users/{admin.id}/api-keys/{own["id"]}', headers=csrf(admin_session))).status_code == 204


# --- service accounts ------------------------------------------------------------------------------------------------


async def test_service_account_lifecycle(client: httpx2.AsyncClient, anonymous: httpx2.AsyncClient, admin_session: str, db: AsyncSession) -> None:
  created = await client.post('/api/v1/service-accounts', json={'name': 'ci-sync', 'description': 'GitLab CI'}, headers=csrf(admin_session))
  assert created.status_code == 201
  account_id = created.json()['id']
  assert uuid.UUID(account_id).version == 7
  assert (await client.post('/api/v1/service-accounts', json={'name': 'ci-sync'}, headers=csrf(admin_session))).status_code == 409
  assert (await client.post('/api/v1/service-accounts', json={'name': 'Bad Name'}, headers=csrf(admin_session))).status_code == 422

  await confirm(client, admin_session)
  key = await client.post(f'/api/v1/service-accounts/{account_id}/api-keys', json={'name': 'pipeline', 'expires_in_days': 90}, headers=csrf(admin_session))
  assert key.status_code == 201
  token = key.json()['token']

  async with anonymous:
    me = await anonymous.get('/api/v1/permissions', headers=bearer(token))
    assert me.status_code == 200  # authenticated, but without global permissions
    assert (await anonymous.get('/api/v1/users', headers=bearer(token))).status_code == 403
    assert (await anonymous.get('/api/v1/me/api-keys', headers=bearer(token))).status_code == 403

    account = await fresh(db, ServiceAccount, ServiceAccount.id == uuid.UUID(account_id))
    assert account.last_seen_at is not None

    disabled = await client.patch(f'/api/v1/service-accounts/{account_id}', json={'status': 'disabled'}, headers=csrf(admin_session))
    assert disabled.json()['status'] == 'disabled'
    assert (await anonymous.get('/api/v1/permissions', headers=bearer(token))).status_code == 401

  assert (await client.delete(f'/api/v1/service-accounts/{account_id}', headers=csrf(admin_session))).status_code == 204
  assert await db.scalar(sa.select(sa.func.count()).select_from(ApiKey)) == 0


ROOM = {'kind': 'room', 'name': 'blue', 'display_name': 'Blue room', 'email': 'blue@rooms.example.org'}


async def test_service_account_roles(client: httpx2.AsyncClient, anonymous: httpx2.AsyncClient, admin_session: str) -> None:
  roles = {role['name']: role['id'] for role in (await client.get('/api/v1/roles')).json()}
  created = await client.post('/api/v1/service-accounts', json={'name': 'shared-ci', 'role_ids': [roles['resource-manager']]}, headers=csrf(admin_session))
  assert created.status_code == 201
  body = created.json()
  assert ([role['name'] for role in body['roles']], body['permissions']) == (['resource-manager'], ['resource.manage'])
  await confirm(client, admin_session)
  token = (await client.post(f'/api/v1/service-accounts/{body["id"]}/api-keys', json={'name': 'ci', 'expires_in_days': 1}, headers=csrf(admin_session))).json()[
    'token'
  ]

  async with anonymous:
    assert (await anonymous.post('/api/v1/principals', json=ROOM, headers=bearer(token))).status_code == 201
    cleared = await client.patch(f'/api/v1/service-accounts/{body["id"]}', json={'role_ids': []}, headers=csrf(admin_session))
    assert (cleared.json()['roles'], cleared.json()['permissions']) == ([], [])
    assert (await anonymous.post('/api/v1/principals', json=ROOM | {'name': 'again'}, headers=bearer(token))).status_code == 403


async def test_service_account_keys_need_a_browser_session(client: httpx2.AsyncClient, anonymous: httpx2.AsyncClient, admin_session: str) -> None:
  admin_key = (await create_key(client, admin_session)).json()['token']
  account_id = (await client.post('/api/v1/service-accounts', json={'name': 'ci'}, headers=csrf(admin_session))).json()['id']

  async with anonymous:
    response = await anonymous.post(f'/api/v1/service-accounts/{account_id}/api-keys', json={'name': 'x', 'expires_in_days': 1}, headers=bearer(admin_key))

  assert response.status_code == 403
