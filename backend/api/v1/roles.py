"""Role administration (`user.manage`) and the permission catalogue."""

import uuid
from typing import Annotated

import fastapi
import sqlalchemy as sa

from backend.api.v1.schemas import PermissionCatalog, RoleCreate, RoleOut, RoleUpdate
from backend.auth.permissions import GlobalPermission
from backend.auth.principal import CurrentPrincipal, Principal, require
from backend.db.engine import DbSession
from backend.db.models import Role
from backend.services import users as user_service

router = fastapi.APIRouter(tags=['roles'])

UserManager = Annotated[Principal, fastapi.Depends(require(GlobalPermission.USER_MANAGE))]


@router.get('/permissions')
async def list_permissions(_principal: CurrentPrincipal) -> PermissionCatalog:
  """All global permissions.

  Args:
    _principal: Any logged-in caller.

  Returns:
    The catalogue.
  """
  return PermissionCatalog(global_permissions=list(GlobalPermission))


@router.get('/roles')
async def list_roles(session: DbSession, _actor: UserManager) -> list[RoleOut]:
  """All roles.

  Args:
    session: The database session.
    _actor: A user manager.

  Returns:
    The roles, ordered by name.
  """
  return [RoleOut.of(role) for role in await session.scalars(sa.select(Role).order_by(Role.name))]


@router.post('/roles', status_code=201)
async def create_role(body: RoleCreate, session: DbSession, actor: UserManager) -> RoleOut:
  """Create a custom role.

  Args:
    body: The new role.
    session: The database session.
    actor: A user manager.

  Returns:
    The role.
  """
  return RoleOut.of(await user_service.create_role(session, actor, name=body.name, description=body.description, permissions=body.permissions))


@router.get('/roles/{role_id}')
async def get_role(role_id: uuid.UUID, session: DbSession, _actor: UserManager) -> RoleOut:
  """Show a role.

  Args:
    role_id: The role.
    session: The database session.
    _actor: A user manager.

  Returns:
    The role.
  """
  return RoleOut.of(await user_service.get_role(session, role_id))


@router.patch('/roles/{role_id}')
async def update_role(role_id: uuid.UUID, body: RoleUpdate, session: DbSession, actor: UserManager) -> RoleOut:
  """Change a role.

  Args:
    role_id: The role.
    body: The changes.
    session: The database session.
    actor: A user manager.

  Returns:
    The role.
  """
  role = await user_service.update_role(
    session, actor, await user_service.get_role(session, role_id), name=body.name, description=body.description, permissions=body.permissions
  )
  return RoleOut.of(role)


@router.delete('/roles/{role_id}', status_code=204)
async def delete_role(role_id: uuid.UUID, session: DbSession, actor: UserManager) -> None:
  """Delete a custom role.

  Args:
    role_id: The role.
    session: The database session.
    actor: A user manager.
  """
  await user_service.delete_role(session, actor, await user_service.get_role(session, role_id))
