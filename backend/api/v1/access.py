"""Dependencies of the calendar and contacts endpoints: the DAV caller behind a session, and collections it may see."""

import uuid
from typing import Annotated

import fastapi

from backend.api import state as app_state
from backend.auth.permissions import GlobalPermission
from backend.auth.principal import CurrentPrincipal
from backend.dav.auth import caller_of
from backend.dav.errors import DavError
from backend.dav.privileges import Privilege
from backend.db.engine import DbSession
from backend.db.models import Collection, CollectionKind, DavPrincipal, DavPrincipalKind, Item
from backend.services import access, collections
from backend.services.access import Caller

RESOURCE_KINDS = frozenset({DavPrincipalKind.ROOM, DavPrincipalKind.RESOURCE})


async def _caller(request: fastapi.Request, session: DbSession, principal: CurrentPrincipal) -> Caller:
  return await caller_of(session, principal, admin_content_access=app_state.settings(request).dav.admin_content_access)


CurrentCaller = Annotated[Caller, fastapi.Depends(_caller)]


async def collection_of(
  session: DbSession, caller: Caller, collection_id: uuid.UUID, privilege: Privilege = Privilege.READ_CONTENT
) -> tuple[Collection, Privilege]:
  """Load a collection the caller may use.

  Args:
    session: The database session.
    caller: Who asks.
    collection_id: The collection.
    privilege: What is needed (any of the given ones).

  Returns:
    The collection and all privileges of the caller on it.

  Raises:
    DavError: 404 if the caller may not even see it, 403 without the privilege.
  """
  collection = await collections.get(session, collection_id)
  mask = await access.privileges_on(session, caller, collection)
  if not mask & (Privilege.READ | privilege) or collection.kind in collections.SCHEDULING_KINDS:
    raise DavError(404, 'collection not found')
  if not mask & privilege:
    raise DavError(403, 'permission denied')
  return collection, mask


async def item_of(session: DbSession, caller: Caller, item_id: uuid.UUID, kind: CollectionKind) -> tuple[Item, Collection, Privilege]:
  """Load an object the caller may read.

  Args:
    session: The database session.
    caller: Who asks.
    item_id: The object.
    kind: Kind of its collection.

  Returns:
    The object, its collection and the caller's privileges.

  Raises:
    DavError: 404 if it does not exist or the caller may not read it.
  """
  item = await session.get(Item, item_id)
  if item is None:
    raise DavError(404, 'not found')
  collection, mask = await collection_of(session, caller, item.collection_id)
  if collection.kind != kind or not mask & Privilege.READ_CONTENT:
    raise DavError(404, 'not found')
  return item, collection, mask


async def administrable(session: DbSession, caller: Caller, principal: CurrentPrincipal, collection_id: uuid.UUID) -> Collection:
  """Load a collection whose settings and grants the caller may change.

  That is its owner, whoever was given `manage`, and administrators (who do not get to see its content by this).

  Args:
    session: The database session.
    caller: Who asks.
    principal: The account, with its global permissions.
    collection_id: The collection.

  Returns:
    The collection.

  Raises:
    DavError: 404 if it does not exist for the caller, 403 without the right.
  """
  collection = await collections.get(session, collection_id)
  if collection.kind not in collections.SCHEDULING_KINDS:
    if manages(principal, collection.owner):
      return collection
    mask = await access.privileges_on(session, caller, collection)
    if mask & Privilege.WRITE_ACL:
      return collection
    if mask & Privilege.READ:
      raise DavError(403, 'permission denied')
  raise DavError(404, 'collection not found')


def manages(principal: CurrentPrincipal, owner: DavPrincipal) -> bool:
  """Whether global permissions allow managing the collections of a principal.

  Args:
    principal: The account.
    owner: The owner of the collections.

  Returns:
    True for `collection.manage`, and for `resource.manage` with rooms and resources.
  """
  return principal.has(GlobalPermission.COLLECTION_MANAGE) or (owner.kind in RESOURCE_KINDS and principal.has(GlobalPermission.RESOURCE_MANAGE))
