"""Groups of users and service accounts (`user.manage`); collections can be shared with them."""

import datetime as dt
import uuid
from typing import Annotated

import fastapi
import pydantic

from backend.api import state as app_state
from backend.api.v1.schemas import Description, Identifier, Strict
from backend.auth.permissions import GlobalPermission
from backend.auth.principal import Principal, require
from backend.db.engine import DbSession
from backend.db.models import CollectionKind, Group, GroupMember, ServiceAccount, User
from backend.services import groups as group_service

router = fastapi.APIRouter(prefix='/groups', tags=['groups'])

UserManager = Annotated[Principal, fastapi.Depends(require(GlobalPermission.USER_MANAGE))]


class GroupCreate(Strict):
  """New group.

  Attributes:
    name: Unique name.
    description: What it is for.
    calendar: Name of a first calendar; empty = none.
  """

  name: Identifier
  description: Description = ''
  calendar: Annotated[str, pydantic.Field(max_length=200)] = ''


class GroupUpdate(Strict):
  """Change a group.

  Attributes:
    name: New name.
    description: New description.
  """

  name: Identifier | None = None
  description: Description | None = None


class MemberAdd(Strict):
  """Add a user or a service account (exactly one).

  Attributes:
    user_id: The user.
    service_account_id: The service account.
  """

  user_id: uuid.UUID | None = None
  service_account_id: uuid.UUID | None = None


class GroupMemberOut(pydantic.BaseModel):
  """A group member.

  Attributes:
    id: The membership.
    user_id: The user, if the member is a user.
    service_account_id: The service account, if the member is a service account.
    label: E-mail of the user or name of the service account.
    created_at: When it was added.
  """

  id: uuid.UUID
  user_id: uuid.UUID | None
  service_account_id: uuid.UUID | None
  label: str
  created_at: dt.datetime


class GroupCollectionOut(pydantic.BaseModel):
  """A calendar or address book of a group.

  Attributes:
    id: The collection.
    kind: Calendar or address book.
    display_name: Its name.
    color: Its colour.
  """

  id: uuid.UUID
  kind: CollectionKind
  display_name: str
  color: str | None


class GroupOut(pydantic.BaseModel):
  """A group with its members.

  Attributes:
    id: The group.
    name: Unique name.
    description: What it is for.
    principal_id: The owner of its collections.
    members: Its members, ordered by label.
    collections: Its calendars and address books.
    created_at: When it was created.
  """

  id: uuid.UUID
  name: str
  description: str
  principal_id: uuid.UUID
  members: list[GroupMemberOut]
  collections: list[GroupCollectionOut]
  created_at: dt.datetime


async def _member_out(session: DbSession, member: GroupMember) -> GroupMemberOut:
  if member.user_id is not None:
    user = await session.get(User, member.user_id)
    label = user.email if user is not None else str(member.user_id)
  else:
    account = await session.get(ServiceAccount, member.service_account_id)
    label = account.name if account is not None else str(member.service_account_id)
  return GroupMemberOut(id=member.id, user_id=member.user_id, service_account_id=member.service_account_id, label=label, created_at=member.created_at)


async def _out(session: DbSession, group: Group) -> GroupOut:
  members = sorted([await _member_out(session, member) for member in group.members], key=lambda member: member.label)
  owned = [
    GroupCollectionOut(id=row.id, kind=row.kind, display_name=row.display_name, color=row.color) for row in await group_service.collections_of(session, group)
  ]
  return GroupOut(
    id=group.id,
    name=group.name,
    description=group.description,
    principal_id=(await group_service.principal_of(session, group)).id,
    members=members,
    collections=owned,
    created_at=group.created_at,
  )


@router.get('')
async def list_groups(session: DbSession, _actor: UserManager) -> list[GroupOut]:
  """All groups with their members.

  Args:
    session: The database session.
    _actor: A user manager.

  Returns:
    The groups, ordered by name.
  """
  return [await _out(session, group) for group in await group_service.list_groups(session)]


@router.post('', status_code=201)
async def create_group(body: GroupCreate, session: DbSession, _actor: UserManager) -> GroupOut:
  """Create a group.

  Args:
    body: The new group.
    session: The database session.
    _actor: A user manager.

  Returns:
    The group.
  """
  group = await group_service.create_group(session, name=body.name, description=body.description, calendar=body.calendar.strip())
  return await _out(session, group)


@router.get('/{group_id}')
async def get_group(group_id: uuid.UUID, session: DbSession, _actor: UserManager) -> GroupOut:
  """Show a group.

  Args:
    group_id: The group.
    session: The database session.
    _actor: A user manager.

  Returns:
    The group.
  """
  return await _out(session, await group_service.get_group(session, group_id))


@router.patch('/{group_id}')
async def update_group(group_id: uuid.UUID, body: GroupUpdate, session: DbSession, _actor: UserManager) -> GroupOut:
  """Rename a group or change its description.

  Args:
    group_id: The group.
    body: The changes.
    session: The database session.
    _actor: A user manager.

  Returns:
    The group.
  """
  group = await group_service.get_group(session, group_id)
  return await _out(session, await group_service.update_group(session, group, name=body.name, description=body.description))


@router.delete('/{group_id}', status_code=204)
async def delete_group(group_id: uuid.UUID, session: DbSession, _actor: UserManager) -> None:
  """Delete a group (its principal, collections and grants go with it).

  Args:
    group_id: The group.
    session: The database session.
    _actor: A user manager.
  """
  await group_service.delete_group(session, await group_service.get_group(session, group_id))


@router.post('/{group_id}/members', status_code=201)
async def add_member(group_id: uuid.UUID, body: MemberAdd, request: fastapi.Request, session: DbSession, _actor: UserManager) -> GroupMemberOut:
  """Add a user or a service account.

  Args:
    group_id: The group.
    body: The member.
    request: The current request.
    session: The database session.
    _actor: A user manager.

  Returns:
    The membership.
  """
  group = await group_service.get_group(session, group_id)
  settings = app_state.settings(request).dav
  member = await group_service.add_member(session, group, user_id=body.user_id, service_account_id=body.service_account_id, settings=settings)
  return await _member_out(session, member)


@router.delete('/{group_id}/members/{member_id}', status_code=204)
async def remove_member(group_id: uuid.UUID, member_id: uuid.UUID, session: DbSession, _actor: UserManager) -> None:
  """Remove a member.

  Args:
    group_id: The group.
    member_id: The membership.
    session: The database session.
    _actor: A user manager.
  """
  await group_service.remove_member(session, await group_service.get_group(session, group_id), member_id)
