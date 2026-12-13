"""Tests for single sign-on against a fake provider."""

import time
import urllib.parse
from typing import Any

import fastapi
import httpx2
import pydantic
import pytest
import sqlalchemy as sa
from joserfc import jwk
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.oidc import OidcClient
from backend.auth.permissions import BuiltinRole, GlobalPermission
from backend.auth.principal import Principal
from backend.db.models import LinkedVia, OidcIdentity, OidcRoleMapping, RoleSource, User, UserRole, UserSession, UserStatus
from backend.services import users as user_service
from backend.settings import OidcSettings, Settings
from tests.conftest import ORIGIN, make_user
from tests.fake_idp import CLIENT_ID, CLIENT_SECRET, ISSUER, FakeProvider
from tests.test_auth import browser, confirm, csrf, logged_in

pytestmark = pytest.mark.anyio

SESSION_COOKIE = '__Host-horae_session'


def oidc_settings(**changes: Any) -> OidcSettings:
  values: dict[str, Any] = {
    'enabled': True,
    'issuer': ISSUER,
    'client_id': CLIENT_ID,
    'client_secret': CLIENT_SECRET,
    'redirect_uri': f'{ORIGIN}/api/v1/auth/oidc/callback',
  }
  return OidcSettings(**(values | changes))


@pytest.fixture
def provider() -> FakeProvider:
  return FakeProvider()


@pytest.fixture
def configure(app: fastapi.FastAPI, settings: Settings, provider: FakeProvider) -> Any:
  def apply(**changes: Any) -> None:
    oidc = oidc_settings(**changes)
    app.state.settings = settings.model_copy(update={'oidc': oidc})
    app.state.oidc = OidcClient(oidc, transport=httpx2.MockTransport(provider.handle))

  apply()
  return apply


def claims_for(sub: str, email: str, *, verified: bool = True, groups: list[str] | None = None, name: str = 'Sso User') -> dict[str, Any]:
  return {'sub': sub, 'email': email, 'email_verified': verified, 'name': name, 'groups': groups or []}


async def sso(client: httpx2.AsyncClient, provider: FakeProvider, claims: dict[str, Any], *, start: str = '/api/v1/auth/oidc/login') -> httpx2.Response:
  """Run the browser round trip; returns the callback response."""
  redirect = await client.get(start)
  assert redirect.status_code == 303, redirect.text
  location = redirect.headers['location']
  assert location.startswith(f'{ISSUER}/authorize?')
  code = provider.authorize(location, claims)
  state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(location).query))['state']
  return await client.get('/api/v1/auth/oidc/callback', params={'code': code, 'state': state})


def error_of(response: httpx2.Response) -> str | None:
  query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(response.headers['location']).query))
  return query.get('error')


async def fresh_user(db: AsyncSession, email: str) -> User | None:
  return await db.scalar(sa.select(User).where(User.email == email).execution_options(populate_existing=True))


async def count(db: AsyncSession, model: type[Any]) -> int:
  return await db.scalar(sa.select(sa.func.count()).select_from(model)) or 0


# --- provisioning ----------------------------------------------------------------------------------------------------


@pytest.mark.usefixtures('configure')
async def test_first_login_creates_blocked_user_until_enabled(client: httpx2.AsyncClient, provider: FakeProvider, db: AsyncSession) -> None:
  response = await sso(client, provider, claims_for('u-1', 'New.User@Example.org', name='New User'))

  assert response.status_code == 303
  assert response.headers['location'] == '/login?error=account_pending'
  assert SESSION_COOKIE not in response.headers.get('set-cookie', '')
  user = await fresh_user(db, 'new.user@example.org')
  assert user is not None
  assert (user.status, user.allow_password, user.password_hash, user.full_name) == (UserStatus.BLOCKED, False, None, 'New User')

  user.status = UserStatus.ACTIVE
  await db.commit()
  response = await sso(client, provider, claims_for('u-1', 'new.user@example.org'))
  assert response.headers['location'] == '/'
  me = (await client.get('/api/v1/auth/me')).json()
  assert (me['email'], me['auth_method'], me['restriction']) == ('new.user@example.org', 'oidc', None)


@pytest.mark.usefixtures('configure')
async def test_provisioning_uses_the_common_email_rule(client: httpx2.AsyncClient, provider: FakeProvider, db: AsyncSession) -> None:
  # a provider's address must pass the same rule as users created in the UI or CLI (.test is fine, garbage is not)
  ok = await sso(client, provider, claims_for('u-ok', 'dev@lab.test'))
  bad = await sso(client, provider, claims_for('u-bad', 'not an address'))

  assert ok.headers['location'] == '/login?error=account_pending'
  assert await fresh_user(db, 'dev@lab.test') is not None
  assert error_of(bad) == 'email_invalid'


async def test_auto_activate(client: httpx2.AsyncClient, configure: Any, provider: FakeProvider) -> None:
  configure(auto_activate=True)

  response = await sso(client, provider, claims_for('u-2', 'auto@example.org'))

  assert response.headers['location'] == '/'
  assert (await client.get('/api/v1/auth/me')).status_code == 200


async def test_oidc_login_skips_mfa(client: httpx2.AsyncClient, configure: Any, provider: FakeProvider, db: AsyncSession) -> None:
  configure(auto_activate=True, link_verified_email=True)
  user = await make_user(db, 'mfa@example.org')
  user.otp_required = True
  await db.commit()

  await sso(client, provider, claims_for('u-3', 'mfa@example.org'))

  assert (await client.get('/api/v1/auth/me')).json()['restriction'] is None


# --- linking ---------------------------------------------------------------------------------------------------------


async def test_verified_email_links_existing_account(client: httpx2.AsyncClient, configure: Any, provider: FakeProvider, db: AsyncSession) -> None:
  configure(link_verified_email=True)
  alice = await make_user(db, 'alice@example.org', BuiltinRole.ADMIN)

  response = await sso(client, provider, claims_for('alice-sub', 'ALICE@example.org'))

  assert response.headers['location'] == '/'
  identity = (await db.scalars(sa.select(OidcIdentity))).one()
  assert (identity.user_id, identity.linked_via.value) == (alice.id, 'email')
  me = (await client.get('/api/v1/auth/me')).json()
  assert me['email'] == 'alice@example.org'
  assert 'admin' in me['permissions']


@pytest.mark.parametrize(('verified', 'link_enabled'), [(False, True), (True, False)])
async def test_email_collision_without_trusted_link_is_refused(
  client: httpx2.AsyncClient, configure: Any, provider: FakeProvider, db: AsyncSession, *, verified: bool, link_enabled: bool
) -> None:
  configure(link_verified_email=link_enabled, auto_activate=True)
  await make_user(db, 'alice@example.org')

  response = await sso(client, provider, claims_for('attacker', 'alice@example.org', verified=verified))

  assert error_of(response) == 'email_in_use'
  assert await count(db, OidcIdentity) == 0


async def test_user_without_oidc_permission_is_refused(client: httpx2.AsyncClient, configure: Any, provider: FakeProvider, db: AsyncSession) -> None:
  configure(link_verified_email=True)
  user = await make_user(db, 'pw-only@example.org')
  user.allow_oidc = False
  await db.commit()

  assert error_of(await sso(client, provider, claims_for('x', 'pw-only@example.org'))) == 'oidc_not_allowed'


@pytest.mark.usefixtures('configure')
async def test_self_service_link_and_unlink(app: fastapi.FastAPI, client: httpx2.AsyncClient, provider: FakeProvider, db: AsyncSession) -> None:
  await make_user(db, 'bob@example.org')
  token = (await logged_in(client, 'bob@example.org'))['csrf_token']

  assert (await client.post('/api/v1/me/oidc/link', headers=csrf(token))).status_code == 403  # a stolen session is not enough
  await confirm(client, token)
  started = await client.post('/api/v1/me/oidc/link', headers=csrf(token))
  assert started.status_code == 200
  location = started.json()['url']
  code = provider.authorize(location, claims_for('bob-at-idp', 'bob.other@example.org'))
  state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(location).query))['state']
  done = await client.get('/api/v1/auth/oidc/callback', params={'code': code, 'state': state})
  assert done.headers['location'] == '/?linked=1'

  identities = (await client.get('/api/v1/me/oidc')).json()
  assert [(item['subject'], item['linked_via']) for item in identities] == [('bob-at-idp', 'self')]

  # the same provider account cannot be linked to someone else
  await make_user(db, 'carol@example.org')
  async with browser(app) as carol:
    carol_token = (await logged_in(carol, 'carol@example.org'))['csrf_token']
    await confirm(carol, carol_token)
    location = (await carol.post('/api/v1/me/oidc/link', headers=csrf(carol_token))).json()['url']
    code = provider.authorize(location, claims_for('bob-at-idp', 'x@example.org'))
    state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(location).query))['state']
    assert error_of(await carol.get('/api/v1/auth/oidc/callback', params={'code': code, 'state': state})) == 'identity_in_use'

  # unlinking is a sensitive change: a session that is not confirmed is refused
  await db.execute(sa.update(UserSession).values(confirmed_at=None))
  await db.commit()
  assert (await client.request('DELETE', f'/api/v1/me/oidc/{identities[0]["id"]}', headers=csrf(token))).status_code == 403
  await confirm(client, token)
  assert (await client.request('DELETE', f'/api/v1/me/oidc/{identities[0]["id"]}', headers=csrf(token))).status_code == 204


@pytest.mark.usefixtures('configure')
async def test_link_requires_csrf(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  await make_user(db, 'bob@example.org')
  await logged_in(client, 'bob@example.org')

  assert (await client.post('/api/v1/me/oidc/link')).status_code == 403


async def test_only_login_method_cannot_be_unlinked(client: httpx2.AsyncClient, configure: Any, provider: FakeProvider) -> None:
  configure(auto_activate=True)
  await sso(client, provider, claims_for('solo', 'solo@example.org'))
  me = (await client.get('/api/v1/auth/me')).json()
  token = me['csrf_token']
  identity = (await client.get('/api/v1/me/oidc')).json()[0]

  # an account without a password confirms by signing in at the provider again
  location = (await client.post('/api/v1/me/confirmation/oidc', headers=csrf(token))).json()['url']
  query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(location).query))
  claims = claims_for('solo', 'solo@example.org')
  claims['auth_time'] = int(time.time())
  assert error_of(await client.get('/api/v1/auth/oidc/callback', params={'code': provider.authorize(location, claims), 'state': query['state']})) is None

  response = await client.request('DELETE', f'/api/v1/me/oidc/{identity["id"]}', headers=csrf(token))

  assert response.status_code == 409


async def test_a_password_that_cannot_log_in_does_not_keep_an_identity(
  client: httpx2.AsyncClient, configure: Any, provider: FakeProvider, db: AsyncSession
) -> None:
  # a stored password counts as a way to log in only when it can be used to log in
  configure(auto_activate=True)
  user = await make_user(db, 'locked@example.org')
  user.allow_password = False
  db.add(OidcIdentity(user_id=user.id, issuer=ISSUER, subject='locked-at-idp', linked_via=LinkedVia.SELF))
  await db.commit()

  await sso(client, provider, claims_for('locked-at-idp', 'locked@example.org'))
  me = (await client.get('/api/v1/auth/me')).json()
  token = me['csrf_token']
  identity = (await client.get('/api/v1/me/oidc')).json()[0]

  location = (await client.post('/api/v1/me/confirmation/oidc', headers=csrf(token))).json()['url']
  query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(location).query))
  claims = claims_for('locked-at-idp', 'locked@example.org')
  claims['auth_time'] = int(time.time())
  assert error_of(await client.get('/api/v1/auth/oidc/callback', params={'code': provider.authorize(location, claims), 'state': query['state']})) is None

  response = await client.request('DELETE', f'/api/v1/me/oidc/{identity["id"]}', headers=csrf(token))

  assert response.status_code == 409  # the identity is the only way to log in


# --- role mapping ----------------------------------------------------------------------------------------------------


async def test_role_mapping_is_synced_at_each_login(client: httpx2.AsyncClient, configure: Any, provider: FakeProvider, db: AsyncSession) -> None:
  configure(auto_activate=True)
  admin = await make_user(db, 'admin@example.org', BuiltinRole.ADMIN)
  manager = await user_service.builtin_role(db, BuiltinRole.RESOURCE_MANAGER)
  db.add(OidcRoleMapping(claim_value='facility', role_id=manager.id))
  await db.commit()

  await sso(client, provider, claims_for('p-1', 'janitor@example.org', groups=['facility', 'nul\x00byte']))
  assert 'resource.manage' in (await client.get('/api/v1/auth/me')).json()['permissions']

  user = await fresh_user(db, 'janitor@example.org')
  assert user is not None
  user_role = await user_service.builtin_role(db, BuiltinRole.USER)
  db.add(UserRole(user_id=user.id, role_id=user_role.id, source=RoleSource.MANUAL))
  await db.commit()

  await sso(client, provider, claims_for('p-1', 'janitor@example.org', groups=[]))
  user = await fresh_user(db, 'janitor@example.org')
  assert user is not None
  assert sorted(role.name for role in user.roles) == ['user']  # mapped role gone, manual role kept
  assert admin.id != user.id


async def test_mapping_never_removes_the_last_admin(client: httpx2.AsyncClient, configure: Any, provider: FakeProvider, db: AsyncSession) -> None:
  configure(auto_activate=True)
  admin_role = await user_service.builtin_role(db, BuiltinRole.ADMIN)
  db.add(OidcRoleMapping(claim_value='ops', role_id=admin_role.id))
  await db.commit()
  await sso(client, provider, claims_for('boss', 'boss@example.org', groups=['ops']))

  await sso(client, provider, claims_for('boss', 'boss@example.org', groups=[]))

  boss = await fresh_user(db, 'boss@example.org')
  assert boss is not None
  assert GlobalPermission.ADMIN in boss.global_permissions


@pytest.mark.usefixtures('app', 'configure')
async def test_role_mapping_api_respects_escalation_rules(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  admin = await make_user(db, 'admin@example.org', BuiltinRole.ADMIN)
  principal = Principal.for_user(admin.id, admin.email, admin.global_permissions)
  await user_service.create_role(db, principal, name='managers', description='', permissions={GlobalPermission.USER_MANAGE})
  await db.commit()
  await make_user(db, 'manager@example.org', 'managers')
  token = (await logged_in(client, 'manager@example.org'))['csrf_token']
  roles = {role['name']: role['id'] for role in (await client.get('/api/v1/roles')).json()}

  to_admin = await client.post('/api/v1/oidc/role-mappings', json={'claim_value': 'x', 'role_id': roles['admin']}, headers=csrf(token))
  to_user = await client.post('/api/v1/oidc/role-mappings', json={'claim_value': 'staff', 'role_id': roles['user']}, headers=csrf(token))

  assert to_admin.status_code == 403
  assert to_user.status_code == 201
  assert [(item['claim_value'], item['role_name']) for item in (await client.get('/api/v1/oidc/role-mappings')).json()] == [('staff', 'user')]


# --- protocol attacks ------------------------------------------------------------------------------------------------


async def test_state_must_match_browser_and_is_single_use(app: fastapi.FastAPI, client: httpx2.AsyncClient, configure: Any, provider: FakeProvider) -> None:
  configure(auto_activate=True)
  redirect = await client.get('/api/v1/auth/oidc/login')
  location = redirect.headers['location']
  state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(location).query))['state']
  code = provider.authorize(location, claims_for('s', 's@example.org'))

  async with browser(app) as other_browser:
    assert error_of(await other_browser.get('/api/v1/auth/oidc/callback', params={'code': code, 'state': state})) == 'invalid_state'

  assert (await client.get('/api/v1/auth/oidc/callback', params={'code': code, 'state': state})).headers['location'] == '/'
  client.cookies.set('__Host-horae_oidc', state)
  assert error_of(await client.get('/api/v1/auth/oidc/callback', params={'code': code, 'state': state})) == 'invalid_state'


@pytest.mark.parametrize(
  ('tamper', 'expected'),
  [
    ({'token': {'nonce': 'other'}}, 'invalid_token'),
    ({'token': {'aud': 'someone-else'}}, 'invalid_token'),
    ({'token': {'aud': [CLIENT_ID, 'other'], 'azp': 'other'}}, 'invalid_token'),
    ({'token': {'iss': 'https://evil.example'}}, 'invalid_token'),
    ({'token': {'exp': 1000}}, 'invalid_token'),
    ({'header': {'alg': 'none'}}, 'invalid_token'),
    ({'header': {'alg': 'HS256'}, 'hmac': True}, 'invalid_token'),
    ({'foreign_key': True}, 'invalid_token'),
  ],
)
async def test_invalid_id_tokens_are_rejected(
  client: httpx2.AsyncClient, configure: Any, provider: FakeProvider, db: AsyncSession, *, tamper: dict[str, Any], expected: str
) -> None:
  configure(auto_activate=True)
  provider.token_overrides = tamper.get('token', {})
  provider.header_overrides = tamper.get('header', {})
  if tamper.get('hmac'):
    provider.signing_key = jwk.OctKey.import_key(CLIENT_SECRET.encode() * 2)
  if tamper.get('foreign_key'):
    provider.signing_key = jwk.RSAKey.generate_key(2048, parameters={'kid': 'k1'})

  response = await sso(client, provider, claims_for('t', 't@example.org'))

  assert error_of(response) == expected
  assert await count(db, User) == 0
  assert SESSION_COOKIE not in response.headers.get('set-cookie', '')


@pytest.mark.usefixtures('configure')
async def test_wrong_pkce_verifier_fails_at_the_provider(client: httpx2.AsyncClient, provider: FakeProvider) -> None:
  redirect = await client.get('/api/v1/auth/oidc/login')
  location = redirect.headers['location']
  code = provider.authorize(location, claims_for('p', 'p@example.org'))
  provider.codes[code]['challenge'] = 'not-the-challenge'
  state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(location).query))['state']

  assert error_of(await client.get('/api/v1/auth/oidc/callback', params={'code': code, 'state': state})) == 'provider_error'


async def test_provider_error_and_userinfo_fallback(client: httpx2.AsyncClient, configure: Any, provider: FakeProvider) -> None:
  configure(auto_activate=True)
  redirect = await client.get('/api/v1/auth/oidc/login')
  state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(redirect.headers['location']).query))['state']
  assert error_of(await client.get('/api/v1/auth/oidc/callback', params={'error': 'access_denied', 'state': state})) == 'provider_denied'

  # no e-mail in the ID token: taken from userinfo (whose subject must match)
  provider.userinfo = {'sub': 'ui', 'email': 'from-userinfo@example.org', 'email_verified': True}
  response = await sso(client, provider, {'sub': 'ui'})
  assert response.headers['location'] == '/'
  assert (await client.get('/api/v1/auth/me')).json()['email'] == 'from-userinfo@example.org'


@pytest.mark.usefixtures('configure')
async def test_providers_endpoint(app: fastapi.FastAPI, client: httpx2.AsyncClient) -> None:
  assert (await client.get('/api/v1/auth/providers')).json() == {'password': True, 'oidc': True, 'oidc_display_name': 'Single sign-on'}
  app.state.oidc = None
  assert (await client.get('/api/v1/auth/providers')).json()['oidc'] is False
  assert (await client.get('/api/v1/auth/oidc/login')).status_code == 404


@pytest.mark.parametrize(
  'changes',
  [
    {'client_id': None},
    {'client_secret': None},
    {'client_secret_file': '/etc/horae/oidc_client_secret'},  # unknown keys fail loudly
    {'allowed_algorithms': ('RS256', 'HS256')},
    {'success_redirect': 'https://evil.example/'},
    {'error_redirect': '//evil.example'},
  ],
)
def test_oidc_settings_validation(changes: dict[str, Any]) -> None:
  with pytest.raises(pydantic.ValidationError):
    oidc_settings(**changes)


@pytest.mark.usefixtures('configure')
async def test_accounts_are_not_linked_by_email_unless_configured(client: httpx2.AsyncClient, provider: FakeProvider, db: AsyncSession) -> None:
  await make_user(db, 'admin@example.org', BuiltinRole.ADMIN)

  assert error_of(await sso(client, provider, claims_for('attacker', 'admin@example.org', verified=True))) == 'email_in_use'


async def test_an_unreachable_provider_is_not_an_internal_error(client: httpx2.AsyncClient, app: fastapi.FastAPI, configure: Any) -> None:
  configure()

  def unreachable(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError('no route', request=request)

  app.state.oidc = OidcClient(oidc_settings(), transport=httpx2.MockTransport(unreachable))

  assert error_of(await client.get('/api/v1/auth/oidc/login')) == 'provider_error'
