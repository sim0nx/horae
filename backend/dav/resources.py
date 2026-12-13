"""Mapping URLs of the DAV tree to resources."""

import dataclasses
import enum
import urllib.parse
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.dav import urls
from backend.dav.errors import DavError, not_found
from backend.dav.privileges import Privilege
from backend.db.models import Binding, Collection, CollectionKind, DavPrincipal, Item
from backend.services import access, collections, items, principals
from backend.services.access import Caller

if TYPE_CHECKING:
  import uuid


class ResourceKind(enum.StrEnum):
  """Kinds of resources in the DAV tree.

  Attributes:
    ROOT: `/dav/`.
    PRINCIPALS: The collection of principals.
    PRINCIPAL: One principal.
    HOMES: The collection of calendar or address book homes.
    HOME: The calendar or address book home of a principal.
    COLLECTION: A calendar, address book, inbox or outbox.
    ITEM: A calendar or address object.
    UNMAPPED: A free URL in a home (where MKCOL or MKCALENDAR can create a collection).
  """

  ROOT = 'root'
  PRINCIPALS = 'principals'
  PRINCIPAL = 'principal'
  HOMES = 'homes'
  HOME = 'home'
  COLLECTION = 'collection'
  ITEM = 'item'
  UNMAPPED = 'unmapped'


@dataclasses.dataclass(slots=True)
class Resource:
  """A resource as seen under one URL (a bound collection has several).

  Attributes:
    kind: What it is.
    url: Its path, percent-encoded; collections end with `/`.
    home: Kind of home it belongs to (calendar or address book).
    principal: The principal, or the owner of the home.
    collection: The collection, for collections and their members.
    binding: The binding it was reached through.
    item: The object; None for a free URL in a collection.
    name: Last URL segment, decoded.
  """

  kind: ResourceKind
  url: str
  home: CollectionKind | None = None
  principal: DavPrincipal | None = None
  collection: Collection | None = None
  binding: Binding | None = None
  item: Item | None = None
  name: str = ''

  @property
  def owner(self) -> DavPrincipal | None:
    """The owner of the content (for bound collections not the owner of the home).

    Returns:
      The principal.
    """
    return self.collection.owner if self.collection is not None else self.principal

  def need_collection(self) -> Collection:
    """The collection of a collection or object resource.

    Returns:
      The collection.

    Raises:
      DavError: 405 for other resources.
    """
    if self.collection is None:
      raise DavError(405, 'not allowed on this resource')
    return self.collection


_HOMES = {'calendars': CollectionKind.CALENDAR, 'addressbooks': CollectionKind.ADDRESSBOOK}


def decode_path(raw_path: str) -> list[str]:
  """Split a percent-encoded path below `/dav/`.

  Args:
    raw_path: The path, starting with `/dav`.

  Returns:
    The decoded segments, without empty ones at the end.

  Raises:
    DavError: 400 for invalid encodings, 404 outside of the tree.
  """
  if raw_path != '/dav' and not raw_path.startswith(urls.ROOT):
    raise not_found()
  try:
    segments = [urllib.parse.unquote(part, errors='strict') for part in raw_path.removeprefix('/dav').strip('/').split('/')]
  except UnicodeDecodeError as exc:
    raise DavError(400, 'invalid percent-encoding in the URL') from exc
  if any('\x00' in segment for segment in segments):  # no name has one, and PostgreSQL refuses to look for it
    raise not_found()
  return [] if segments == [''] else segments


def path_of(href: str) -> str:
  """The path of an href, which may be a path or an absolute URL.

  Args:
    href: The value of a `DAV:href` or a Destination header.

  Returns:
    The percent-encoded path.

  Raises:
    DavError: 400 if it is not a URL.
  """
  try:
    return urllib.parse.urlsplit(href.strip()).path
  except ValueError as exc:
    raise DavError(400, 'invalid URL') from exc


async def resolve(session: AsyncSession, raw_path: str) -> Resource:  # noqa: PLR0911  # one return per form of URL
  """Find the resource at a URL (access is checked by the caller).

  Args:
    session: The database session.
    raw_path: The percent-encoded path.

  Returns:
    The resource; objects and collections that do not exist yet come back with `item`/`collection` None.

  Raises:
    DavError: 404 if no resource is or can be there.
  """
  match decode_path(raw_path):
    case []:
      return Resource(ResourceKind.ROOT, urls.ROOT)
    case ['principals']:
      return Resource(ResourceKind.PRINCIPALS, urls.PRINCIPALS)
    case ['principals', name]:
      principal = await _principal(session, name)
      return Resource(ResourceKind.PRINCIPAL, urls.principal_url(principal), principal=principal, name=name)
    case [area] if area in _HOMES:
      return Resource(ResourceKind.HOMES, f'{urls.ROOT}{area}/', home=_HOMES[area])
    case [area, name] if area in _HOMES:
      principal = await _principal(session, name)
      return home_of(principal, _HOMES[area])
    case [area, name, segment] if area in _HOMES:
      return await _member_of_home(session, await _principal(session, name), _HOMES[area], segment)
    case [area, name, segment, item_name] if area in _HOMES:
      parent = await _member_of_home(session, await _principal(session, name), _HOMES[area], segment)
      if parent.collection is None:
        raise DavError(404, 'the collection does not exist')
      return object_in(parent, item_name, await items.find(session, parent.collection, item_name))
    case _:
      raise not_found()


async def _principal(session: AsyncSession, name: str) -> DavPrincipal:
  principal = await principals.by_name(session, name)
  if principal is None:
    raise not_found()
  return principal


def home_of(principal: DavPrincipal, kind: CollectionKind) -> Resource:
  """A principal's home.

  Args:
    principal: The principal.
    kind: Calendar or address book.

  Returns:
    The resource.
  """
  return Resource(ResourceKind.HOME, urls.home_url(principal, kind), home=kind, principal=principal, name=principal.name)


def existing(resource: Resource) -> Resource:
  """Refuse a free URL.

  Args:
    resource: A result of `resolve`.

  Returns:
    The resource.

  Raises:
    DavError: 404 if nothing is there.
  """
  if resource.kind == ResourceKind.UNMAPPED or (resource.kind == ResourceKind.ITEM and resource.item is None):
    raise not_found()
  return resource


def object_in(parent: Resource, name: str, item: Item | None) -> Resource:
  """A member of a collection, under the URL of that collection.

  Args:
    parent: The collection.
    name: URL segment.
    item: The object, if it exists.

  Returns:
    The resource.
  """
  return Resource(
    ResourceKind.ITEM,
    parent.url + urls.quote(name),
    home=parent.home,
    principal=parent.principal,
    collection=parent.collection,
    binding=parent.binding,
    item=item,
    name=name,
  )


def _collection_in(home: Resource, collection: Collection, binding: Binding | None) -> Resource:
  name = binding.name if binding is not None else collection.name
  return Resource(
    ResourceKind.COLLECTION,
    f'{home.url}{urls.quote(name)}/',
    home=home.home,
    principal=home.principal,
    collection=collection,
    binding=binding,
    name=name,
  )


def own_collection(collection: Collection) -> Resource:
  """A collection under its owner's home.

  Args:
    collection: The collection.

  Returns:
    The resource.
  """
  kind = CollectionKind.ADDRESSBOOK if collection.kind == CollectionKind.ADDRESSBOOK else CollectionKind.CALENDAR
  return _collection_in(home_of(collection.owner, kind), collection, None)


async def _member_of_home(session: AsyncSession, principal: DavPrincipal, kind: CollectionKind, segment: str) -> Resource:
  home = home_of(principal, kind)
  kinds = [kind]
  if kind == CollectionKind.CALENDAR and segment in collections.RESERVED_NAMES:
    kinds = [CollectionKind(segment)]
  query = sa.select(Collection).where(Collection.owner_id == principal.id, Collection.kind.in_(kinds), Collection.name == segment)
  collection = await session.scalar(query)
  if collection is not None:
    return _collection_in(home, collection, None)
  binding = await session.scalar(sa.select(Binding).where(Binding.principal_id == principal.id, Binding.kind == kind, Binding.name == segment))
  if binding is not None:
    return _collection_in(home, binding.collection, binding)
  return Resource(ResourceKind.UNMAPPED, f'{home.url}{urls.quote(segment)}/', home=kind, principal=principal, name=segment)


async def privileges(session: AsyncSession, caller: Caller, resource: Resource) -> Privilege:
  """What a caller may do with a resource.

  Args:
    session: The database session.
    caller: Who acts.
    resource: The resource.

  Returns:
    The effective privileges.
  """
  if resource.collection is not None:
    return await access.privileges_on(session, caller, resource.collection)
  signed_in = Privilege.READ | Privilege.READ_PRIVILEGES
  if resource.principal is not None:
    mask = await access.privileges_on_owner(session, caller, resource.principal)
    # everyone who signed in may look principals up (to share with and to invite them)
    return mask | signed_in if resource.kind == ResourceKind.PRINCIPAL else mask
  return signed_in


async def members(session: AsyncSession, caller: Caller, resource: Resource) -> list[Resource]:
  """Members of a resource the caller may see, except the objects of a collection (see `member_parts`).

  Args:
    session: The database session.
    caller: Who asks.
    resource: The collection resource.

  Returns:
    The members (depth 1).
  """
  match resource.kind:
    case ResourceKind.ROOT:
      return [
        Resource(ResourceKind.PRINCIPALS, urls.PRINCIPALS),
        Resource(ResourceKind.HOMES, urls.CALENDARS, home=CollectionKind.CALENDAR),
        Resource(ResourceKind.HOMES, urls.ADDRESSBOOKS, home=CollectionKind.ADDRESSBOOK),
      ]
    case ResourceKind.PRINCIPALS:
      rows = (await session.scalars(sa.select(DavPrincipal).order_by(DavPrincipal.name))).all()
      return [Resource(ResourceKind.PRINCIPAL, urls.principal_url(row), principal=row, name=row.name) for row in rows]
    case ResourceKind.HOMES if resource.home is not None:
      groups = await access.group_principals(session, caller.principal)
      return [home_of(principal, resource.home) for principal in (caller.principal, *groups)]
    case ResourceKind.HOME:
      return await _home_members(session, caller, resource)
    case _:
      return []


async def member_parts(session: AsyncSession, caller: Caller, resource: Resource) -> AsyncIterator[list[Resource]]:
  """Members of any resource, also the objects of a collection, bit by bit (see `items.in_parts`).

  Args:
    session: The database session.
    caller: Who asks.
    resource: The collection resource.

  Yields:
    Some of the members (depth 1).
  """
  if resource.kind != ResourceKind.COLLECTION or resource.collection is None:
    yield await members(session, caller, resource)
    return
  async for part in items.in_parts(session, Item.collection_id == resource.collection.id):
    yield [object_in(resource, row.name, row) for row in part]


async def _home_members(session: AsyncSession, caller: Caller, home: Resource) -> list[Resource]:
  if home.principal is None or home.home is None:
    return []
  kinds = [home.home]
  if home.home == CollectionKind.CALENDAR:
    kinds += [CollectionKind.INBOX, CollectionKind.OUTBOX]
  found = [_collection_in(home, row, None) for row in await collections.owned(session, home.principal, *kinds)]
  found += [_collection_in(home, row.collection, row) for row in await collections.bindings_of(session, home.principal, home.home)]
  return [member for member in found if await privileges(session, caller, member) & Privilege.READ]


def resource_id(resource: Resource) -> str | None:
  """`DAV:resource-id` (RFC 5842): the same for every URL of a resource.

  Args:
    resource: The resource.

  Returns:
    A `urn:uuid:` URI, None for resources without an identity of their own.
  """
  identity: uuid.UUID | None = None
  if resource.item is not None:
    identity = resource.item.id
  elif resource.kind == ResourceKind.COLLECTION and resource.collection is not None:
    identity = resource.collection.id
  elif resource.kind == ResourceKind.PRINCIPAL and resource.principal is not None:
    identity = resource.principal.id
  return f'urn:uuid:{identity}' if identity is not None else None
