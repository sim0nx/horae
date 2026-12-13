"""Who may do what on calendars and address books: ownership plus grants, shared by the DAV tree and the web API."""

import dataclasses
import uuid

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.dav.privileges import READ_ONLY, Privilege
from backend.db.models import Collection, CollectionKind, DavPrincipal, Grant, GranteeKind, GroupMember


@dataclasses.dataclass(slots=True)
class Caller:
  """The acting principal with everything grants can refer to.

  Attributes:
    principal: The principal.
    identities: Ids of the principal and its groups.
    read_only: The credential can only read.
    content_admin: May access the content of every collection (`dav.admin_content_access`).
    cache: Privileges already computed in this request, by collection or owner.
  """

  principal: DavPrincipal
  identities: frozenset[uuid.UUID]
  read_only: bool = False
  content_admin: bool = False
  cache: dict[uuid.UUID, Privilege] = dataclasses.field(default_factory=dict)

  def limited(self, mask: Privilege) -> Privilege:
    """Apply the limits of the credential.

    Args:
      mask: Privileges of the principal.

    Returns:
      What the credential may use of them.
    """
    return mask & READ_ONLY if self.read_only else mask


async def caller_for(session: AsyncSession, principal: DavPrincipal, *, read_only: bool = False, content_admin: bool = False) -> Caller:
  """Build the caller of a principal, resolving its groups.

  Args:
    session: The database session.
    principal: The principal.
    read_only: The credential can only read.
    content_admin: The caller may access every collection's content.

  Returns:
    The caller.
  """
  groups = await group_principals(session, principal)
  return Caller(principal, frozenset({principal.id, *(group.id for group in groups)}), read_only, content_admin)


async def group_principals(session: AsyncSession, principal: DavPrincipal) -> list[DavPrincipal]:
  """Principals of the groups a principal is a member of.

  Args:
    session: The database session.
    principal: The member.

  Returns:
    The groups, by name.
  """
  if principal.user_id is not None:
    member = GroupMember.user_id == principal.user_id
  elif principal.service_account_id is not None:
    member = GroupMember.service_account_id == principal.service_account_id
  else:
    return []
  query = sa.select(DavPrincipal).join(GroupMember, GroupMember.group_id == DavPrincipal.group_id).where(member).order_by(DavPrincipal.name)
  return list((await session.scalars(query)).all())


def _applies(caller: Caller) -> sa.ColumnElement[bool]:
  return sa.or_(Grant.grantee_kind == GranteeKind.AUTHENTICATED, Grant.grantee_id.in_(caller.identities))


def _union(masks: list[int]) -> Privilege:
  result = Privilege.NONE
  for mask in masks:
    result |= Privilege(mask)
  return result


async def privileges_on_owner(session: AsyncSession, caller: Caller, owner: DavPrincipal) -> Privilege:
  """Privileges on everything a principal owns (its principal resource, homes and future collections).

  Args:
    session: The database session.
    caller: Who acts.
    owner: The owning principal.

  Returns:
    The effective privileges.
  """
  if owner.id in caller.cache:
    return caller.cache[owner.id]
  if caller.principal.id == owner.id or caller.content_admin:
    mask = Privilege.ALL
  else:
    mask = _union(list((await session.scalars(sa.select(Grant.privileges).where(Grant.owner_id == owner.id, _applies(caller)))).all()))
  caller.cache[owner.id] = caller.limited(mask)
  return caller.cache[owner.id]


async def privileges_on(session: AsyncSession, caller: Caller, collection: Collection) -> Privilege:
  """Privileges on a collection.

  Args:
    session: The database session.
    caller: Who acts.
    collection: The collection.

  Returns:
    The effective privileges.
  """
  if collection.id in caller.cache:
    return caller.cache[collection.id]
  mask = await privileges_on_owner(session, caller, collection.owner)
  if mask != Privilege.ALL:
    direct = await session.scalars(sa.select(Grant.privileges).where(Grant.collection_id == collection.id, _applies(caller)))
    mask |= caller.limited(_union(list(direct.all())))
  if collection.kind == CollectionKind.ADDRESSBOOK and not mask & Privilege.READ_CONTENT:
    # an address book has no busy times: "everything, but only free or busy" does not include it
    mask &= ~(Privilege.READ_FREE_BUSY | Privilege.QUERY_FREEBUSY)
  caller.cache[collection.id] = mask
  return mask


async def accessible(session: AsyncSession, caller: Caller) -> list[tuple[Collection, Privilege]]:
  """Calendars and address books a caller can see: own ones and shared ones (not those open to everybody only by free/busy).

  Args:
    session: The database session.
    caller: Who asks.

  Returns:
    The collections with the caller's privileges, ordered by owner and name.
  """
  # only grants that show something: nearly every principal lets everyone deliver invitations
  granted = sa.select(Grant).where(_applies(caller), Grant.privileges.bitwise_and(int(Privilege.READ)) != 0).subquery()
  conditions = [
    Collection.id.in_(sa.select(granted.c.collection_id).where(granted.c.collection_id.is_not(None))),
    Collection.owner_id.in_(sa.select(granted.c.owner_id).where(granted.c.owner_id.is_not(None))),
    Collection.owner_id == caller.principal.id,
  ]
  query = sa.select(Collection).where(sa.or_(*conditions)).order_by(Collection.sort_order, Collection.display_name, Collection.id)
  result = [(row, await privileges_on(session, caller, row)) for row in (await session.scalars(query)).all()]
  return [(row, mask) for row, mask in result if mask & Privilege.READ]


def sees_details(caller: Caller, collection: Collection, mask: Privilege) -> bool:
  """Whether PRIVATE and CONFIDENTIAL objects are shown completely.

  Args:
    caller: Who reads.
    collection: The collection.
    mask: The caller's privileges on it.

  Returns:
    True for the owner and for principals who manage the collection.
  """
  return caller.principal.id == collection.owner_id or bool(mask & Privilege.WRITE_ACL)
