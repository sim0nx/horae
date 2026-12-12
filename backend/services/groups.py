"""Groups: named sets of users and service accounts, collections can be shared with; managed by `user.manage` only."""

import uuid

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.problems import Problem
from backend.db.models import Group, GroupMember, ServiceAccount, User
from backend.services import principals


async def get_group(session: AsyncSession, group_id: uuid.UUID) -> Group:
  """Load a group.

  Args:
    session: The database session.
    group_id: Its id.

  Returns:
    The group.

  Raises:
    Problem: 404 if it does not exist.
  """
  group = await session.get(Group, group_id)
  if group is None:
    raise Problem(404, 'Group not found')
  return group


async def list_groups(session: AsyncSession) -> list[Group]:
  """All groups.

  Args:
    session: The database session.

  Returns:
    The groups, ordered by name.
  """
  return list((await session.scalars(sa.select(Group).order_by(Group.name))).all())


async def _ensure_name_free(session: AsyncSession, name: str) -> None:
  if await session.scalar(sa.select(Group.id).where(Group.name == name)) is not None:
    raise Problem(409, 'Conflict', 'a group with this name exists')


async def create_group(session: AsyncSession, *, name: str, description: str) -> Group:
  """Create a group.

  Args:
    session: The database session.
    name: Unique name.
    description: What it is for.

  Returns:
    The group.

  Raises:
    Problem: 409 for a taken name.
  """
  await _ensure_name_free(session, name)
  group = Group(name=name, description=description, members=[])
  session.add(group)
  await session.flush()
  await principals.create_for_group(session, group)
  return group


async def update_group(session: AsyncSession, group: Group, *, name: str | None, description: str | None) -> Group:
  """Rename a group or change its description.

  Args:
    session: The database session.
    group: The group.
    name: New name.
    description: New description.

  Returns:
    The group.

  Raises:
    Problem: 409 for a taken name.
  """
  if name is not None and name != group.name:
    await _ensure_name_free(session, name)
    group.name = name
  if description is not None:
    group.description = description
  await session.flush()
  await principals.sync_group(session, group)
  return group


async def delete_group(session: AsyncSession, group: Group) -> None:
  """Delete a group, its memberships and the collections it owns.

  Args:
    session: The database session.
    group: The group.
  """
  await session.delete(group)
  await session.flush()


async def add_member(session: AsyncSession, group: Group, *, user_id: uuid.UUID | None = None, service_account_id: uuid.UUID | None = None) -> GroupMember:
  """Add a user or a service account (exactly one) to a group.

  Args:
    session: The database session.
    group: The group.
    user_id: The user to add.
    service_account_id: The service account to add.

  Returns:
    The membership.

  Raises:
    Problem: 404 for an unknown member, 409 if already a member, 422 unless exactly one member is given.
  """
  if (user_id is None) == (service_account_id is None):
    raise Problem(422, 'Validation failed', 'give either user_id or service_account_id')
  if user_id is not None:
    if await session.get(User, user_id) is None:
      raise Problem(404, 'User not found')
    duplicate = any(member.user_id == user_id for member in group.members)
  else:
    if await session.get(ServiceAccount, service_account_id) is None:
      raise Problem(404, 'Service account not found')
    duplicate = any(member.service_account_id == service_account_id for member in group.members)
  if duplicate:
    raise Problem(409, 'Conflict', 'already a member')
  member = GroupMember(group_id=group.id, user_id=user_id, service_account_id=service_account_id)
  group.members.append(member)
  await session.flush()
  return member


async def remove_member(session: AsyncSession, group: Group, member_id: uuid.UUID) -> None:
  """Remove a membership.

  Args:
    session: The database session.
    group: The group.
    member_id: The membership.

  Raises:
    Problem: 404 if it is not a membership of this group.
  """
  member = next((member for member in group.members if member.id == member_id), None)
  if member is None:
    raise Problem(404, 'Member not found')
  group.members.remove(member)
  await session.flush()
