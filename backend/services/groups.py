"""Groups: named sets of users and service accounts, collections can be shared with; managed by `user.manage` only."""

import uuid

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.problems import Problem
from backend.dav.privileges import Privilege
from backend.db.models import Binding, Collection, CollectionKind, DavPrincipal, Group, GroupMember, ServiceAccount, User
from backend.services import access, collections, principals, quotas
from backend.settings import DavSettings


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


async def create_group(session: AsyncSession, *, name: str, description: str, calendar: str = '') -> Group:
  """Create a group.

  Args:
    session: The database session.
    name: Unique name.
    description: What it is for.
    calendar: Display name of a first calendar; '' = none.

  Returns:
    The group.

  Raises:
    Problem: 409 for a taken name.
  """
  await _ensure_name_free(session, name)
  group = Group(name=name, description=description, members=[])
  session.add(group)
  await session.flush()
  await principals.create_for_group(session, group, calendar=calendar)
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


async def principal_of(session: AsyncSession, group: Group) -> DavPrincipal:
  """The principal that owns the collections of a group.

  Args:
    session: The database session.
    group: The group.

  Returns:
    The principal.
  """
  return (await session.scalars(sa.select(DavPrincipal).where(DavPrincipal.group_id == group.id))).one()


async def collections_of(session: AsyncSession, group: Group) -> list[Collection]:
  """Calendars and address books of a group.

  Args:
    session: The database session.
    group: The group.

  Returns:
    The collections, in display order.
  """
  return await collections.owned(session, await principal_of(session, group), CollectionKind.CALENDAR, CollectionKind.ADDRESSBOOK)


async def _reads(session: AsyncSession, principal: DavPrincipal, collection: Collection) -> bool:
  return bool(await access.privileges_on(session, await access.caller_for(session, principal), collection) & Privilege.READ)


async def _show(session: AsyncSession, principal: DavPrincipal, collection: Collection, settings: DavSettings) -> None:
  # into the home of a member, where devices look for calendars; everybody can hide it again
  if await _reads(session, principal, collection) and await quotas.may_bind(session, principal, settings):
    await collections.bind(session, principal, collection)


async def show_to_members(session: AsyncSession, collection: Collection, settings: DavSettings) -> None:
  """Show a new collection on the devices of the members, if it belongs to a group.

  Args:
    session: The database session.
    collection: The collection.
    settings: DAV settings (limits).
  """
  if collection.owner.group_id is None:
    return
  same = sa.or_(GroupMember.user_id == DavPrincipal.user_id, GroupMember.service_account_id == DavPrincipal.service_account_id)
  query = sa.select(DavPrincipal).join(GroupMember, same).where(GroupMember.group_id == collection.owner.group_id)
  for principal in (await session.scalars(query)).all():
    await _show(session, principal, collection, settings)


async def _member_principal(session: AsyncSession, member: GroupMember) -> DavPrincipal | None:
  same = DavPrincipal.user_id == member.user_id if member.user_id is not None else DavPrincipal.service_account_id == member.service_account_id
  return await session.scalar(sa.select(DavPrincipal).where(same))


async def add_member(
  session: AsyncSession,
  group: Group,
  *,
  user_id: uuid.UUID | None = None,
  service_account_id: uuid.UUID | None = None,
  settings: DavSettings | None = None,
) -> GroupMember:
  """Add a user or a service account (exactly one) to a group, whose collections then appear on their devices.

  Args:
    session: The database session.
    group: The group.
    user_id: The user to add.
    service_account_id: The service account to add.
    settings: DAV settings (limits).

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
  if (principal := await _member_principal(session, member)) is not None:
    for collection in await collections_of(session, group):
      await _show(session, principal, collection, settings or DavSettings())
  return member


async def remove_member(session: AsyncSession, group: Group, member_id: uuid.UUID) -> None:
  """Remove a membership; the collections of the group disappear from the devices, unless they are shared otherwise.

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
  principal = await _member_principal(session, member)
  group.members.remove(member)
  await session.flush()
  if principal is None:
    return
  for collection in await collections_of(session, group):
    if not await _reads(session, principal, collection):
      await session.execute(sa.delete(Binding).where(Binding.principal_id == principal.id, Binding.collection_id == collection.id))
