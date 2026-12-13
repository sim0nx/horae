"""User administration (`user.manage`)."""

import uuid
from typing import Annotated

import fastapi
import sqlalchemy as sa

from backend.api import state as app_state
from backend.api.v1.schemas import PasswordSet, UserCreate, UserList, UserOut, UserUpdate
from backend.auth.permissions import GlobalPermission
from backend.auth.principal import Principal, require
from backend.db.engine import DbSession
from backend.db.models import User, UserStatus
from backend.services import users as user_service

router = fastapi.APIRouter(prefix='/users', tags=['users'])

UserManager = Annotated[Principal, fastapi.Depends(require(GlobalPermission.USER_MANAGE))]


def _audited(request: fastapi.Request, user: User) -> User:
  # label the audit event with the user's e-mail; the target id stays the UUID
  request.state.audit_target = ('user', str(user.id), user.email)
  return user


async def _load(request: fastapi.Request, session: DbSession, user_id: uuid.UUID) -> User:
  return _audited(request, await user_service.get_user(session, user_id))


@router.get('')
async def list_users(
  session: DbSession,
  _actor: UserManager,
  q: Annotated[str | None, fastapi.Query(max_length=200)] = None,
  offset: Annotated[int, fastapi.Query(ge=0)] = 0,
  limit: Annotated[int, fastapi.Query(ge=1, le=200)] = 50,
) -> UserList:
  """List users, optionally filtered by e-mail or name.

  Args:
    session: The database session.
    _actor: A user manager.
    q: Substring of e-mail or name.
    offset: Page start.
    limit: Page size.

  Returns:
    A page of users.
  """
  query = sa.select(User)
  if q is not None and q.strip():
    needle = q.strip().lower()
    query = query.where(sa.or_(User.email.contains(needle, autoescape=True), sa.func.lower(User.full_name).contains(needle, autoescape=True)))
  total = await session.scalar(sa.select(sa.func.count()).select_from(query.subquery())) or 0
  users = (await session.scalars(query.order_by(User.email).offset(offset).limit(limit))).all()
  return UserList(items=[UserOut.of(user) for user in users], total=total)


@router.post('', status_code=201)
async def create_user(body: UserCreate, request: fastapi.Request, session: DbSession, actor: UserManager) -> UserOut:
  """Create a user.

  Args:
    body: The new user.
    request: The current request.
    session: The database session.
    actor: A user manager.

  Returns:
    The user.
  """
  user = await user_service.create_user(
    session,
    actor,
    email=body.email,
    full_name=body.full_name,
    password=body.password,
    role_ids=body.role_ids,
    allow_password=body.allow_password,
    allow_oidc=body.allow_oidc,
    otp_required=body.otp_required,
    must_change_password=body.must_change_password,
    dav=app_state.settings(request).dav,
  )
  return UserOut.of(_audited(request, user))


@router.get('/{user_id}')
async def get_user(user_id: uuid.UUID, session: DbSession, _actor: UserManager) -> UserOut:
  """Show a user.

  Args:
    user_id: The user.
    session: The database session.
    _actor: A user manager.

  Returns:
    The user.
  """
  return UserOut.of(await user_service.get_user(session, user_id))


@router.patch('/{user_id}')
async def update_user(user_id: uuid.UUID, body: UserUpdate, request: fastapi.Request, session: DbSession, actor: UserManager) -> UserOut:
  """Change a user.

  Args:
    user_id: The user.
    body: The changes.
    request: The current request.
    session: The database session.
    actor: A user manager.

  Returns:
    The user.
  """
  user = await user_service.update_user(
    session,
    actor,
    await _load(request, session, user_id),
    email=body.email,
    full_name=body.full_name,
    role_ids=body.role_ids,
    allow_password=body.allow_password,
    allow_oidc=body.allow_oidc,
    otp_required=body.otp_required,
  )
  return UserOut.of(_audited(request, user))  # a changed e-mail shows the new one


@router.delete('/{user_id}', status_code=204)
async def delete_user(user_id: uuid.UUID, request: fastapi.Request, session: DbSession, actor: UserManager) -> None:
  """Delete a user.

  Args:
    user_id: The user.
    request: The current request.
    session: The database session.
    actor: A user manager.
  """
  await user_service.delete_user(session, actor, await _load(request, session, user_id))


@router.post('/{user_id}/enable')
async def enable_user(user_id: uuid.UUID, request: fastapi.Request, session: DbSession, actor: UserManager) -> UserOut:
  """Allow the user to log in again.

  Args:
    user_id: The user.
    request: The current request.
    session: The database session.
    actor: A user manager.

  Returns:
    The user.
  """
  return UserOut.of(await user_service.set_status(session, actor, await _load(request, session, user_id), UserStatus.ACTIVE))


@router.post('/{user_id}/block')
async def block_user(user_id: uuid.UUID, request: fastapi.Request, session: DbSession, actor: UserManager) -> UserOut:
  """Prevent the user from logging in (ends their sessions).

  Args:
    user_id: The user.
    request: The current request.
    session: The database session.
    actor: A user manager.

  Returns:
    The user.
  """
  return UserOut.of(await user_service.set_status(session, actor, await _load(request, session, user_id), UserStatus.BLOCKED))


@router.post('/{user_id}/password')
async def set_password(user_id: uuid.UUID, body: PasswordSet, request: fastapi.Request, session: DbSession, actor: UserManager) -> UserOut:
  """Set a (one-time) password for the user.

  Args:
    user_id: The user.
    body: The password.
    request: The current request.
    session: The database session.
    actor: A user manager.

  Returns:
    The user.
  """
  user = await user_service.admin_set_password(
    session, actor, await _load(request, session, user_id), body.password, must_change=body.must_change, revoke_api_keys=body.revoke_api_keys
  )
  request.state.audit_details = {'revoke_api_keys': body.revoke_api_keys}
  return UserOut.of(user)
