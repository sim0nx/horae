"""Tests for the users/roles/groups API and the rules in backend.services.users."""

import uuid

import fastapi
import httpx2
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.permissions import ALL_GLOBAL_PERMISSIONS, BuiltinRole, GlobalPermission
from backend.auth.principal import Principal
from backend.db.models import AuditEvent, User, UserStatus
from backend.services import users as user_service
from tests.conftest import STRONG_PASSWORD, act_as, make_service_account, make_user

pytestmark = pytest.mark.anyio


async def _role_id(client: httpx2.AsyncClient, name: str) -> str:
  roles = (await client.get('/api/v1/roles')).json()
  return next(str(role['id']) for role in roles if role['name'] == name)


def _principal_of(user: User) -> Principal:
  return Principal.for_user(user.id, user.email, user.global_permissions)


async def test_anonymous_is_401_problem(client: httpx2.AsyncClient) -> None:
  response = await client.get('/api/v1/users')

  assert response.status_code == 401
  assert response.headers['content-type'] == 'application/problem+json'
  assert response.json() == {'type': 'about:blank', 'title': 'Authentication required', 'status': 401}


async def test_without_user_manage_is_403(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession) -> None:
  act_as(app, await make_user(db, 'plain@example.org', BuiltinRole.USER))

  response = await client.get('/api/v1/users')

  assert response.status_code == 403
  assert response.json()['detail'] == 'requires: user.manage'


@pytest.mark.usefixtures('admin')
async def test_create_list_get_user(client: httpx2.AsyncClient) -> None:
  role_id = await _role_id(client, 'resource-manager')

  response = await client.post(
    '/api/v1/users', json={'email': ' Bob@Example.ORG ', 'full_name': 'Bob Builder', 'password': STRONG_PASSWORD, 'role_ids': [role_id]}
  )

  assert response.status_code == 201
  user = response.json()
  assert uuid.UUID(user['id']).version == 7
  assert user['email'] == 'bob@example.org'
  assert user['must_change_password'] is True
  assert user['has_password'] is True
  assert [role['name'] for role in user['roles']] == ['resource-manager']
  assert user['permissions'] == ['resource.manage']
  assert 'password' not in user
  assert 'password_hash' not in user

  listing = (await client.get('/api/v1/users', params={'q': 'BUILD'})).json()
  assert listing['total'] == 1
  assert (await client.get(f'/api/v1/users/{user["id"]}')).json()['email'] == 'bob@example.org'


@pytest.mark.usefixtures('admin')
async def test_create_user_errors(client: httpx2.AsyncClient) -> None:
  duplicate = await client.post('/api/v1/users', json={'email': 'ADMIN@example.org', 'full_name': 'X'})
  weak = await client.post('/api/v1/users', json={'email': 'c@example.org', 'full_name': 'C', 'password': 'short'})
  invalid = await client.post('/api/v1/users', json={'email': 'not-an-email', 'full_name': 'C', 'secret': 1})

  assert duplicate.status_code == 409
  assert weak.status_code == 422
  assert weak.json()['title'] == 'Password rejected'
  assert 'must be at least 16 characters long' in weak.json()['problems']
  assert invalid.status_code == 422
  assert {tuple(error['loc']) for error in invalid.json()['errors']} == {('body', 'email'), ('body', 'secret')}
  assert 'not-an-email' not in invalid.text  # validation errors never echo input


@pytest.mark.usefixtures('admin')
async def test_oidc_only_user_without_password(client: httpx2.AsyncClient) -> None:
  response = await client.post('/api/v1/users', json={'email': 'o@example.org', 'full_name': 'O', 'allow_password': False})

  assert response.status_code == 201
  assert response.json()['has_password'] is False


@pytest.mark.usefixtures('admin')
async def test_update_block_enable_password_delete(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  user = await make_user(db, 'carol@example.org')
  url = f'/api/v1/users/{user.id}'

  assert (await client.patch(url, json={'full_name': 'Carol C', 'otp_required': True})).json()['otp_required'] is True
  assert (await client.post(f'{url}/block')).json()['status'] == 'blocked'
  assert (await client.post(f'{url}/enable')).json()['status'] == 'active'
  reset = await client.post(f'{url}/password', json={'password': 'Another-Strong-Pass-42'})
  assert reset.json()['must_change_password'] is True
  assert (await client.delete(url)).status_code == 204
  assert (await client.get(url)).status_code == 404

  # the audit log names the user by e-mail; the target id stays the UUID
  events = (await db.scalars(sa.select(AuditEvent).where(AuditEvent.target_type == 'user').order_by(AuditEvent.id))).all()
  assert [event.action for event in events] == ['users.update_user', 'users.block_user', 'users.enable_user', 'users.set_password', 'users.delete_user']
  assert {(event.target_id, event.target_label, event.success) for event in events} == {(str(user.id), 'carol@example.org', True)}


async def test_admin_cannot_remove_themselves_as_last_admin(client: httpx2.AsyncClient, admin: User) -> None:
  url = f'/api/v1/users/{admin.id}'
  user_role = await _role_id(client, 'user')

  assert (await client.post(f'{url}/block')).status_code == 409
  assert (await client.delete(url)).status_code == 409
  demote = await client.patch(url, json={'role_ids': [user_role]})
  assert demote.status_code == 409
  assert demote.json()['detail'] == 'this would remove the last active admin'
  assert [role['name'] for role in (await client.get(url)).json()['roles']] == ['admin']  # rolled back


async def test_admin_can_be_removed_when_another_admin_exists(client: httpx2.AsyncClient, admin: User, db: AsyncSession) -> None:
  other = await make_user(db, 'admin2@example.org', BuiltinRole.ADMIN)

  assert (await client.post(f'/api/v1/users/{other.id}/block')).status_code == 200
  assert (await client.post(f'/api/v1/users/{admin.id}/block')).status_code == 409  # self, and the other admin is blocked


async def test_user_manager_cannot_escalate(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession) -> None:
  admin = await make_user(db, 'admin@example.org', BuiltinRole.ADMIN)
  managers = await user_service.create_role(db, _principal_of(admin), name='managers', description='', permissions={GlobalPermission.USER_MANAGE})
  await db.commit()
  manager = await make_user(db, 'manager@example.org', 'managers')
  act_as(app, manager)
  admin_role = await _role_id(client, 'admin')

  grant_admin = await client.post('/api/v1/users', json={'email': 'x@example.org', 'full_name': 'X', 'role_ids': [admin_role]})
  self_promote = await client.patch(f'/api/v1/users/{manager.id}', json={'role_ids': [admin_role, str(managers.id)]})
  reset_admin = await client.post(f'/api/v1/users/{admin.id}/password', json={'password': 'Takeover-Password-99'})
  block_admin = await client.post(f'/api/v1/users/{admin.id}/block')
  admin_role_create = await client.post('/api/v1/roles', json={'name': 'sneaky', 'permissions': ['admin']})
  widen_own_role = await client.patch(f'/api/v1/roles/{managers.id}', json={'permissions': ['user.manage', 'audit.read']})

  for response in (grant_admin, self_promote, reset_admin, block_admin, admin_role_create, widen_own_role):
    assert response.status_code == 403, response.text
  ok = await client.post('/api/v1/users', json={'email': 'y@example.org', 'full_name': 'Y'})
  assert ok.status_code == 201


async def test_user_manager_cannot_escalate_through_service_accounts(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession) -> None:
  admin = await make_user(db, 'admin@example.org', BuiltinRole.ADMIN)
  await user_service.create_role(db, _principal_of(admin), name='managers', description='', permissions={GlobalPermission.USER_MANAGE})
  await db.commit()
  root_ci = await make_service_account(db, 'root-ci', BuiltinRole.ADMIN)
  act_as(app, await make_user(db, 'manager@example.org', 'managers'))
  admin_role = await _role_id(client, 'admin')

  responses = (
    await client.post('/api/v1/service-accounts', json={'name': 'sneaky', 'role_ids': [admin_role]}),
    await client.post('/api/v1/service-accounts', json={'name': 'sneaky', 'role_ids': [await _role_id(client, 'resource-manager')]}),
    await client.patch(f'/api/v1/service-accounts/{root_ci.id}', json={'role_ids': []}),
    await client.patch(f'/api/v1/service-accounts/{root_ci.id}', json={'status': 'disabled'}),
    await client.post(f'/api/v1/service-accounts/{root_ci.id}/api-keys', json={'name': 'takeover', 'expires_in_days': 1}),
    await client.delete(f'/api/v1/service-accounts/{root_ci.id}'),
  )

  for response in responses:
    assert response.status_code == 403, response.text
  plain = await client.post('/api/v1/service-accounts', json={'name': 'plain'})
  assert (plain.status_code, plain.json()['roles']) == (201, [])


@pytest.mark.usefixtures('admin')
async def test_roles_crud_and_builtin_protection(client: httpx2.AsyncClient) -> None:
  created = await client.post('/api/v1/roles', json={'name': 'auditors', 'description': 'read audit', 'permissions': ['audit.read']})
  assert created.status_code == 201
  role_id = created.json()['id']

  updated = await client.patch(f'/api/v1/roles/{role_id}', json={'permissions': ['audit.read', 'collection.manage']})
  assert updated.json()['permissions'] == ['audit.read', 'collection.manage']
  assert (await client.post('/api/v1/roles', json={'name': 'auditors'})).status_code == 409
  assert (await client.post('/api/v1/roles', json={'name': 'Bad Name'})).status_code == 422

  admin_role = await _role_id(client, 'admin')
  assert (await client.delete(f'/api/v1/roles/{admin_role}')).status_code == 409
  assert (await client.patch(f'/api/v1/roles/{admin_role}', json={'name': 'boss'})).status_code == 409
  assert (await client.patch(f'/api/v1/roles/{admin_role}', json={'permissions': []})).status_code == 409
  assert (await client.patch(f'/api/v1/roles/{admin_role}', json={'description': 'All of it'})).status_code == 200

  assert (await client.delete(f'/api/v1/roles/{role_id}')).status_code == 204
  roles = {role['name']: role for role in (await client.get('/api/v1/roles')).json()}
  assert set(roles) == {'admin', 'resource-manager', 'user'}
  assert all(role['builtin'] for role in roles.values())
  assert roles['resource-manager']['permissions'] == ['resource.manage']
  assert roles['user']['permissions'] == []


@pytest.mark.usefixtures('db')
async def test_custom_admin_role_cannot_strand_the_last_admin(client: httpx2.AsyncClient, admin: User) -> None:
  created = (await client.post('/api/v1/roles', json={'name': 'superusers', 'permissions': ['admin']})).json()
  # move the only admin from the built-in role to the custom one
  assert (await client.patch(f'/api/v1/users/{admin.id}', json={'role_ids': [created['id']]})).status_code == 200

  assert (await client.patch(f'/api/v1/roles/{created["id"]}', json={'permissions': ['audit.read']})).status_code == 409
  assert (await client.delete(f'/api/v1/roles/{created["id"]}')).status_code == 409


@pytest.mark.usefixtures('admin')
async def test_permission_catalog(client: httpx2.AsyncClient) -> None:
  catalog = (await client.get('/api/v1/permissions')).json()

  assert catalog['global_permissions'] == [
    'admin',
    'user.manage',
    'resource.manage',
    'collection.manage',
    'audit.read',
  ]


async def test_admin_implies_every_permission(db: AsyncSession) -> None:
  admin = await make_user(db, 'a@example.org', BuiltinRole.ADMIN)

  assert user_service.effective_permissions(admin) == ALL_GLOBAL_PERMISSIONS
  assert admin.status == UserStatus.ACTIVE


@pytest.mark.parametrize('email', ['admin@example.test', 'ops@intranet.local', 'root@localhost', 'Mixed.Case+tag@Example.ORG'])
def test_special_use_domains_are_valid_addresses(email: str) -> None:
  # internal installations use .test/.local etc.; the same rule applies to the API, the CLI and OIDC
  assert user_service.validate_email(email) == email.strip().lower()


@pytest.mark.parametrize(
  'email', ['bad@', '@example.org', 'a b@example.org', 'a@exa_mple.org', 'a..b@example.org', 'a@-x.org', '"q"@example.org', 'a@[10.0.0.1]', 'ä@example.org']
)
def test_invalid_addresses_are_rejected(email: str) -> None:
  with pytest.raises(ValueError, match='not a valid e-mail address'):
    user_service.validate_email(email)


@pytest.mark.usefixtures('admin')
async def test_api_accepts_test_domains_and_rejects_garbage(client: httpx2.AsyncClient) -> None:
  ok = await client.post('/api/v1/users', json={'email': 'Dev@Example.TEST', 'full_name': 'Dev'})
  bad = await client.post('/api/v1/users', json={'email': 'not an address', 'full_name': 'X'})

  assert ok.status_code == 201, ok.text
  assert ok.json()['email'] == 'dev@example.test'
  assert bad.status_code == 422


# --- groups ----------------------------------------------------------------------------------------------------------


@pytest.mark.usefixtures('admin')
async def test_group_lifecycle_with_users_and_service_accounts(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  dev = await make_user(db, 'dev@example.org')
  account_id = (await client.post('/api/v1/service-accounts', json={'name': 'ci'})).json()['id']

  created = await client.post('/api/v1/groups', json={'name': 'platform', 'description': 'Platform team'})
  assert created.status_code == 201
  group_id = created.json()['id']
  assert uuid.UUID(group_id).version == 7
  assert created.json()['members'] == []
  assert (await client.post('/api/v1/groups', json={'name': 'platform'})).status_code == 409
  assert (await client.post('/api/v1/groups', json={'name': 'Bad Name'})).status_code == 422

  members = f'/api/v1/groups/{group_id}/members'
  user_member = await client.post(members, json={'user_id': str(dev.id)})
  account_member = await client.post(members, json={'service_account_id': account_id})
  assert (user_member.status_code, account_member.status_code) == (201, 201)
  assert user_member.json()['label'] == 'dev@example.org'
  assert account_member.json()['label'] == 'ci'
  assert (await client.post(members, json={'user_id': str(dev.id)})).status_code == 409
  assert (await client.post(members, json={})).status_code == 422
  assert (await client.post(members, json={'user_id': str(dev.id), 'service_account_id': account_id})).status_code == 422
  assert (await client.post(members, json={'user_id': str(uuid.uuid4())})).status_code == 404

  group = (await client.get(f'/api/v1/groups/{group_id}')).json()
  assert [member['label'] for member in group['members']] == ['ci', 'dev@example.org']

  renamed = await client.patch(f'/api/v1/groups/{group_id}', json={'name': 'platform-team'})
  assert renamed.json()['name'] == 'platform-team'
  assert (await client.delete(f'{members}/{user_member.json()["id"]}')).status_code == 204
  assert (await client.delete(f'{members}/{user_member.json()["id"]}')).status_code == 404

  # deleting a service account removes its memberships
  assert (await client.delete(f'/api/v1/service-accounts/{account_id}')).status_code == 204
  assert (await client.get(f'/api/v1/groups/{group_id}')).json()['members'] == []

  assert (await client.delete(f'/api/v1/groups/{group_id}')).status_code == 204
  assert (await client.get('/api/v1/groups')).json() == []


async def test_groups_need_user_manage(app: fastapi.FastAPI, client: httpx2.AsyncClient, db: AsyncSession) -> None:
  act_as(app, await make_user(db, 'plain@example.org', BuiltinRole.RESOURCE_MANAGER))

  assert (await client.get('/api/v1/groups')).status_code == 403
  assert (await client.post('/api/v1/groups', json={'name': 'x'})).status_code == 403


async def test_visitors_cannot_fill_the_audit_log(client: httpx2.AsyncClient, db: AsyncSession) -> None:
  for url in ('/api/v1/events', '/api/v1/nothing', '/api/v1/users'):
    assert (await client.post(url, json={})).status_code in {401, 404}
  assert (await db.scalars(sa.select(AuditEvent))).all() == []

  await client.post('/api/v1/auth/login', json={'email': 'nobody@example.org', 'password': 'wrong'})

  assert [(event.action, event.actor_label, event.success) for event in (await db.scalars(sa.select(AuditEvent))).all()] == [
    ('auth.login', 'nobody@example.org', False)
  ]
