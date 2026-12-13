"""Calendars and address books: own and shared ones, sharing, import and export."""

import datetime as dt
import enum
import uuid
from typing import Annotated, Any

import fastapi
import fastapi.responses
import pydantic
import sqlalchemy as sa

from backend.api import free_busy
from backend.api import state as app_state
from backend.api.problems import Problem
from backend.api.v1.access import CurrentCaller, administrable, collection_of, manages
from backend.api.v1.principals import GrantOut, GrantSet, PrincipalOut, apply_grant, public_base, remove_grant
from backend.api.v1.schemas import Description, Name, Strict
from backend.auth.permissions import GlobalPermission
from backend.auth.principal import CurrentPrincipal, Principal, require
from backend.dav import urls
from backend.dav.errors import DavError
from backend.dav.privileges import LEVEL_PRIVILEGES, AccessLevel, Privilege, level_of
from backend.db.base import utcnow
from backend.db.engine import DbSession
from backend.db.models import Binding, Collection, CollectionKind, DavPrincipal, Item
from backend.ical import calendar as ical
from backend.ical import retrieval, times
from backend.services import access, collections, compute, free_busy_links, groups, items, locks, quotas, scheduling, transfer
from backend.services import principals as principal_service
from backend.services.access import Caller

router = fastapi.APIRouter(prefix='/collections', tags=['collections'])

CollectionManager = Annotated[Principal, fastapi.Depends(require(GlobalPermission.COLLECTION_MANAGE))]
Color = Annotated[str, pydantic.StringConstraints(pattern=r'^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$')]
OBJECT_KINDS = (CollectionKind.CALENDAR, CollectionKind.ADDRESSBOOK)


class CollectionOut(pydantic.BaseModel):
  """A calendar or an address book as the caller sees it.

  Attributes:
    id: The collection.
    kind: Calendar or address book.
    name: URL segment.
    display_name: Display name (the caller's own one for shared collections shown in their home).
    description: Description.
    color: Colour (the caller's own one for shared collections shown in their home).
    sort_order: Order in lists.
    components: Component types of a calendar.
    timezone: Timezone of a calendar (IANA name), if one is set and known.
    transparent: Does not count for free/busy.
    owner: The owner.
    is_owner: The caller owns it.
    access: The caller's sharing level.
    can_write: The caller can add and change entries.
    can_manage: The caller can change the settings and share it.
    can_delete: The caller can delete it.
    bound: A shared collection shown in the caller's DAV home.
    is_default: Invitations to the owner are stored here.
    items: Number of entries.
    url: DAV URL (path).
    updated_at: Last change.
  """

  id: uuid.UUID
  kind: CollectionKind
  name: str
  display_name: str
  description: str
  color: str | None
  sort_order: int
  components: list[str]
  timezone: str | None
  transparent: bool
  owner: PrincipalOut
  is_owner: bool
  access: AccessLevel
  can_write: bool
  can_manage: bool
  can_delete: bool
  bound: bool
  is_default: bool
  items: int
  url: str
  updated_at: dt.datetime


class CollectionCreate(Strict):
  """A new calendar or address book.

  Attributes:
    kind: Calendar or address book.
    display_name: Display name.
    description: Description.
    color: Colour.
    components: Component types of a calendar; empty = events, tasks and journals.
    timezone: Timezone of a calendar (IANA name).
    transparent: Does not count for free/busy.
    owner_id: Owner; default: the caller. Others: groups the caller belongs to, and principals the caller manages.
  """

  kind: CollectionKind
  display_name: Name
  description: Description = ''
  color: Color | None = None
  components: list[str] = pydantic.Field(default_factory=list)
  timezone: str | None = None
  transparent: bool = False
  owner_id: uuid.UUID | None = None


class CollectionUpdate(Strict):
  """Partial update.

  Attributes:
    display_name: Display name.
    description: Description.
    color: Colour.
    sort_order: Order in lists.
    timezone: Timezone of a calendar (IANA name), '' removes it.
    transparent: Does not count for free/busy.
  """

  display_name: Name | None = None
  description: Description | None = None
  color: Color | None = None
  sort_order: int | None = pydantic.Field(default=None, ge=0, le=100_000)
  timezone: str | None = None
  transparent: bool | None = None


class CollectionSort(enum.StrEnum):
  """What the list of all collections can be ordered by.

  Attributes:
    OWNER: Name of the owner, then kind and name.
    DISPLAY_NAME: Name.
    KIND: Calendars first, or address books.
    ITEMS: Number of entries.
    UPDATED_AT: Last change.
  """

  OWNER = 'owner'
  DISPLAY_NAME = 'display_name'
  KIND = 'kind'
  ITEMS = 'items'
  UPDATED_AT = 'updated_at'


class CollectionPage(pydantic.BaseModel):
  """A page of all collections (administration).

  Attributes:
    items: The collections of this page.
    total: Number of matching collections.
  """

  items: list[CollectionOut]
  total: int


class FreeBusyLinkOut(pydantic.BaseModel):
  """The free/busy address of a calendar, which works without an account.

  Attributes:
    enabled: It is switched on.
    created_at: Since when.
    url: The address; only in the answer that creates it.
  """

  enabled: bool
  created_at: dt.datetime | None = None
  url: str | None = None


class ImportProblem(pydantic.BaseModel):
  """An entry that could not be imported.

  Attributes:
    uid: Its UID.
    message: Why.
  """

  uid: str
  message: str


class ImportResult(pydantic.BaseModel):
  """Result of an import.

  Attributes:
    created: New entries.
    updated: Replaced entries (same UID).
    failed: Number of entries that could not be imported.
    problems: The first of them.
  """

  created: int
  updated: int
  failed: int
  problems: list[ImportProblem]


def _timezone_name(text: str | None) -> str | None:
  if text is None:
    return None
  zone = next((item.value('TZID') for item in ical.parse_tree(text).children if item.name == 'VTIMEZONE'), '')
  return zone if times.timezone_by_id(zone) is not None else None


def _timezone_object(name: str | None) -> str | None:
  if name is None or not name:
    return None
  try:
    return times.vtimezone(name)
  except ValueError as exc:
    raise DavError(422, str(exc)) from exc


async def _counts(session: DbSession, rows: list[Collection]) -> dict[uuid.UUID, int]:
  query = sa.select(Item.collection_id, sa.func.count()).where(Item.collection_id.in_([row.id for row in rows])).group_by(Item.collection_id)
  return {row[0]: row[1] for row in (await session.execute(query)).all()}


async def present(session: DbSession, caller: Caller, principal: Principal, rows: list[Collection]) -> list[CollectionOut]:
  """Describe collections for the caller.

  Args:
    session: The database session.
    caller: Who asks.
    principal: The caller's account.
    rows: The collections.

  Returns:
    Their API representation, in the same order.
  """
  counts = await _counts(session, rows)
  bindings: dict[uuid.UUID, Binding] = {row.collection_id: row for row in await collections.bindings_of(session, caller.principal)}
  result = []
  for row in rows:
    mask = await access.privileges_on(session, caller, row)
    owner_mask = await access.privileges_on_owner(session, caller, row.owner)
    binding = bindings.get(row.id)
    visible = mask & ~(Privilege.DELIVER_INVITE | Privilege.DELIVER_REPLY) if mask != Privilege.ALL else mask
    level = level_of(visible)
    if level == AccessLevel.CUSTOM:  # show the closest level below what the caller has
      fitting = [item for item in (AccessLevel.MANAGE, AccessLevel.WRITE, AccessLevel.READ, AccessLevel.FREE_BUSY) if LEVEL_PRIVILEGES[item] & ~mask == 0]
      level = next(iter(fitting), AccessLevel.CUSTOM)
    result.append(
      CollectionOut(
        id=row.id,
        kind=row.kind,
        name=row.name,
        display_name=(binding.display_name if binding is not None else None) or row.display_name,
        description=row.description,
        color=(binding.color if binding is not None else None) or row.color,
        sort_order=row.sort_order,
        components=row.components,
        timezone=_timezone_name(row.timezone),
        transparent=row.transparent,
        owner=PrincipalOut.of(row.owner),
        is_owner=row.owner_id == caller.principal.id,
        access=level,
        can_write=bool(mask & Privilege.BIND and mask & Privilege.WRITE_CONTENT),
        can_manage=bool(mask & Privilege.WRITE_ACL) or manages(principal, row.owner),
        can_delete=bool(owner_mask & Privilege.UNBIND) or manages(principal, row.owner),
        bound=binding is not None,
        is_default=row.owner.default_calendar_id == row.id,
        items=counts.get(row.id, 0),
        url=urls.collection_url(row),
        updated_at=row.updated_at,
      )
    )
  return result


def _audited(request: fastapi.Request, row: Collection) -> Collection:
  request.state.audit_target = ('collection', str(row.id), f'{row.owner.name}/{row.display_name}')
  return row


@router.get('')
async def list_collections(session: DbSession, caller: CurrentCaller, principal: CurrentPrincipal, kind: CollectionKind | None = None) -> list[CollectionOut]:
  """Own calendars and address books, and those shared with the caller.

  Args:
    session: The database session.
    caller: The caller.
    principal: The caller's account.
    kind: Only this kind.

  Returns:
    The collections, own ones first.
  """
  kinds = OBJECT_KINDS if kind is None else (kind,)
  rows = [row for row, _mask in await access.accessible(session, caller) if row.kind in OBJECT_KINDS and row.kind in kinds]
  rows.sort(
    key=lambda row: (row.owner_id != caller.principal.id, row.owner.display_name.lower() if row.owner_id != caller.principal.id else '', row.sort_order)
  )
  return await present(session, caller, principal, rows)


@router.get('/all')
async def list_all_collections(
  *,
  session: DbSession,
  caller: CurrentCaller,
  manager: CollectionManager,
  q: Annotated[str, fastapi.Query(max_length=200)] = '',
  owner_id: uuid.UUID | None = None,
  kind: CollectionKind | None = None,
  sort: CollectionSort = CollectionSort.OWNER,
  descending: bool = False,
  offset: Annotated[int, fastapi.Query(ge=0)] = 0,
  limit: Annotated[int, fastapi.Query(ge=1, le=200)] = 50,
) -> CollectionPage:
  """Every calendar and address book (administration): settings and sizes, not the content.

  Args:
    session: The database session.
    caller: The caller.
    manager: Holds `collection.manage`.
    q: Part of the name of the collection or its owner.
    owner_id: Only of this owner.
    kind: Only calendars or only address books.
    sort: What to order by.
    descending: The other way round.
    offset: Page start.
    limit: Page size.

  Returns:
    A page of collections.
  """
  query = sa.select(Collection).join(DavPrincipal, DavPrincipal.id == Collection.owner_id).where(Collection.kind.in_(OBJECT_KINDS))
  if owner_id is not None:
    query = query.where(Collection.owner_id == owner_id)
  if kind is not None:
    query = query.where(Collection.kind == kind)
  if q.strip():
    needle = q.strip().lower()
    columns = (Collection.display_name, DavPrincipal.display_name, DavPrincipal.name)
    query = query.where(sa.or_(*(sa.func.lower(column).contains(needle, autoescape=True) for column in columns)))
  total = await session.scalar(sa.select(sa.func.count()).select_from(query.with_only_columns(Collection.id).subquery())) or 0
  owner, name = sa.func.lower(DavPrincipal.display_name), sa.func.lower(Collection.display_name)
  items_of = sa.select(sa.func.count()).select_from(Item).where(Item.collection_id == Collection.id).scalar_subquery()
  columns_of: dict[CollectionSort, sa.ColumnElement[Any]] = {
    CollectionSort.OWNER: owner,
    CollectionSort.DISPLAY_NAME: name,
    CollectionSort.KIND: sa.case((Collection.kind == CollectionKind.CALENDAR, 0), else_=1),
    CollectionSort.ITEMS: items_of,
    CollectionSort.UPDATED_AT: Collection.__table__.c.updated_at,
  }
  first = columns_of[sort]
  order = (first.desc() if descending else first.asc(), owner, Collection.kind, name, Collection.id)
  rows = list((await session.scalars(query.order_by(*order).offset(offset).limit(limit))).all())
  return CollectionPage(items=await present(session, caller, manager, rows), total=total)


@router.post('', status_code=201)
async def create_collection(
  body: CollectionCreate, request: fastapi.Request, session: DbSession, caller: CurrentCaller, principal: CurrentPrincipal
) -> CollectionOut:
  """Create a calendar or an address book.

  Args:
    body: The collection.
    request: The current request.
    session: The database session.
    caller: The caller.
    principal: The caller's account.

  Returns:
    The collection.

  Raises:
    DavError: 403 for an owner the caller may not create collections for.
    Problem: 422 for another kind.
  """
  if body.kind not in OBJECT_KINDS:
    raise Problem(422, 'Validation failed', 'only calendars and address books can be created')
  owner = await principal_service.get(session, body.owner_id) if body.owner_id is not None else caller.principal
  if not manages(principal, owner) and not await access.privileges_on_owner(session, caller, owner) & Privilege.BIND:
    raise DavError(403, 'permission denied')
  await quotas.check_collections(session, owner, app_state.settings(request).dav)
  row = await collections.create(
    session,
    owner,
    body.kind,
    display_name=body.display_name,
    description=body.description,
    color=body.color,
    components=[name.upper() for name in body.components],
    timezone=_timezone_object(body.timezone),
    transparent=body.transparent,
  )
  await groups.show_to_members(session, row, app_state.settings(request).dav)
  return (await present(session, caller, principal, [_audited(request, row)]))[0]


@router.get('/{collection_id}')
async def get_collection(collection_id: uuid.UUID, session: DbSession, caller: CurrentCaller, principal: CurrentPrincipal) -> CollectionOut:
  """One collection.

  Args:
    collection_id: The collection.
    session: The database session.
    caller: The caller.
    principal: The caller's account.

  Returns:
    The collection.
  """
  row = await collections.get(session, collection_id)
  if row.kind not in OBJECT_KINDS or not manages(principal, row.owner):
    row, _mask = await collection_of(session, caller, collection_id, Privilege.READ)
  return (await present(session, caller, principal, [row]))[0]


@router.patch('/{collection_id}')
async def update_collection(
  *, collection_id: uuid.UUID, body: CollectionUpdate, request: fastapi.Request, session: DbSession, caller: CurrentCaller, principal: CurrentPrincipal
) -> CollectionOut:
  """Change the settings; for a shared collection shown in the own home, name and colour are changed only for the caller.

  Args:
    collection_id: The collection.
    body: The changes.
    request: The current request.
    session: The database session.
    caller: The caller.
    principal: The caller's account.

  Returns:
    The collection.
  """
  binding = next((row for row in await collections.bindings_of(session, caller.principal) if row.collection_id == collection_id), None)
  changes = body.model_fields_set
  if binding is not None and changes <= {'display_name', 'color'}:
    row, _mask = await collection_of(session, caller, collection_id, Privilege.READ)
    if body.display_name is not None:
      binding.display_name = body.display_name
    if 'color' in changes:
      binding.color = body.color
    await session.flush()
    return (await present(session, caller, principal, [_audited(request, row)]))[0]

  row = _audited(request, await administrable(session, caller, principal, collection_id))
  await locks.check(session, row)
  for name in ('display_name', 'description', 'sort_order', 'transparent'):
    value = getattr(body, name)
    if value is not None:
      setattr(row, name, value)
  if 'color' in changes:
    row.color = body.color
  if body.timezone is not None:
    row.timezone = _timezone_object(body.timezone)
  row.updated_at = utcnow()
  await session.flush()
  return (await present(session, caller, principal, [row]))[0]


@router.delete('/{collection_id}', status_code=204)
async def delete_collection(collection_id: uuid.UUID, request: fastapi.Request, session: DbSession, caller: CurrentCaller, principal: CurrentPrincipal) -> None:
  """Delete a collection with everything in it; its meetings are cancelled or declined.

  Args:
    collection_id: The collection.
    request: The current request.
    session: The database session.
    caller: The caller.
    principal: The caller's account.

  Raises:
    DavError: 403 without the right, 409 for the calendar that receives invitations.
  """
  row = _audited(request, await collections.get(session, collection_id))
  if row.kind not in OBJECT_KINDS:
    raise DavError(404, 'collection not found')
  if not manages(principal, row.owner) and not await access.privileges_on_owner(session, caller, row.owner) & Privilege.UNBIND:
    await collection_of(session, caller, collection_id, Privilege.READ)  # 404 if the caller may not even see it
    raise DavError(403, 'only the owner can delete this collection')
  await items.lock_collection(session, row)
  await locks.check_everything(session, row)
  await scheduling.delete_collection(session, row, settings=app_state.settings(request).dav)


# --- sharing ------------------------------------------------------------------------------------------------------------


@router.get('/{collection_id}/grants')
async def list_collection_grants(collection_id: uuid.UUID, session: DbSession, caller: CurrentCaller, principal: CurrentPrincipal) -> list[GrantOut]:
  """Who may access a collection, including those who may access everything of its owner.

  Args:
    collection_id: The collection.
    session: The database session.
    caller: The caller.
    principal: The caller's account.

  Returns:
    The grants.
  """
  row = await administrable(session, caller, principal, collection_id)
  shown = Privilege.READ_CONTENT if row.kind == CollectionKind.ADDRESSBOOK else Privilege.READ
  inherited = [grant for grant in await collections.grants_on(session, row.owner) if grant.mask & shown]
  return [*(GrantOut.of(grant) for grant in await collections.grants_on(session, row)), *(GrantOut.of(grant, inherited=True) for grant in inherited)]


@router.put('/{collection_id}/grants')
async def put_collection_grant(
  *, collection_id: uuid.UUID, body: GrantSet, request: fastapi.Request, session: DbSession, caller: CurrentCaller, principal: CurrentPrincipal
) -> GrantOut:
  """Share a collection; a person then finds it in their calendar application.

  Args:
    collection_id: The collection.
    body: With whom and how.
    request: The current request.
    session: The database session.
    caller: The caller.
    principal: The caller's account.

  Returns:
    The grant.
  """
  row = _audited(request, await administrable(session, caller, principal, collection_id))
  request.state.audit_details = {'grantee': str(body.grantee_id or body.grantee_kind.value), 'level': body.level.value}
  grant = await apply_grant(session, row, body)
  if grant.grantee is not None and grant.grantee.id != row.owner_id and body.level != AccessLevel.FREE_BUSY:
    grantee = await principal_service.get(session, grant.grantee.id)
    # members of a group choose themselves; with very many shared collections, everybody does
    if grantee.group_id is None and await quotas.may_bind(session, grantee, app_state.settings(request).dav):
      await collections.bind(session, grantee, row)
  return grant


@router.delete('/{collection_id}/grants/{grant_id}', status_code=204)
async def delete_collection_grant(
  *, collection_id: uuid.UUID, grant_id: uuid.UUID, request: fastapi.Request, session: DbSession, caller: CurrentCaller, principal: CurrentPrincipal
) -> None:
  """Stop sharing with somebody.

  Args:
    collection_id: The collection.
    grant_id: The grant.
    request: The current request.
    session: The database session.
    caller: The caller.
    principal: The caller's account.
  """
  await remove_grant(session, _audited(request, await administrable(session, caller, principal, collection_id)), grant_id)


@router.put('/{collection_id}/binding')
async def put_binding(
  collection_id: uuid.UUID, request: fastapi.Request, session: DbSession, caller: CurrentCaller, principal: CurrentPrincipal
) -> CollectionOut:
  """Show a shared collection in the own DAV home, so that calendar applications find it.

  Args:
    collection_id: The collection.
    request: The current request.
    session: The database session.
    caller: The caller.
    principal: The caller's account.

  Returns:
    The collection.
  """
  row, _mask = await collection_of(session, caller, collection_id, Privilege.READ)
  await quotas.check_bindings(session, caller.principal, app_state.settings(request).dav)
  await collections.bind(session, caller.principal, _audited(request, row))
  return (await present(session, caller, principal, [row]))[0]


@router.delete('/{collection_id}/binding', status_code=204)
async def delete_binding(collection_id: uuid.UUID, session: DbSession, caller: CurrentCaller) -> None:
  """Remove a shared collection from the own DAV home; the access stays.

  Args:
    collection_id: The collection.
    session: The database session.
    caller: The caller.
  """
  await session.execute(sa.delete(Binding).where(Binding.principal_id == caller.principal.id, Binding.collection_id == collection_id))


# --- free/busy address --------------------------------------------------------------------------------------------------


async def _own_calendar(request: fastapi.Request, session: DbSession, caller: Caller, collection_id: uuid.UUID) -> Collection:
  # whom the world may see busy is the owner's own decision, not that of people who manage the calendar or the server
  if not app_state.settings(request).dav.public_free_busy:
    raise Problem(404, 'Not available', 'free/busy addresses are switched off on this server')
  row, _mask = await collection_of(session, caller, collection_id)
  if row.owner_id != caller.principal.id or row.kind != CollectionKind.CALENDAR:
    raise Problem(403, 'Forbidden', 'only the owner of a calendar can publish when it is busy')
  return row


@router.get('/{collection_id}/free-busy-link')
async def get_free_busy_link(collection_id: uuid.UUID, request: fastapi.Request, session: DbSession, caller: CurrentCaller) -> FreeBusyLinkOut:
  """Whether the free/busy address of an own calendar is switched on.

  Args:
    collection_id: The calendar.
    request: The current request.
    session: The database session.
    caller: The caller.

  Returns:
    The state, without the address: only its hash is stored.
  """
  link = await free_busy_links.get(session, await _own_calendar(request, session, caller, collection_id))
  return FreeBusyLinkOut(enabled=link is not None, created_at=link.created_at if link is not None else None)


@router.put('/{collection_id}/free-busy-link')
async def put_free_busy_link(collection_id: uuid.UUID, request: fastapi.Request, session: DbSession, caller: CurrentCaller) -> FreeBusyLinkOut:
  """Switch on the free/busy address of an own calendar, or replace it by a new one.

  Args:
    collection_id: The calendar.
    request: The current request.
    session: The database session.
    caller: The caller.

  Returns:
    The address, shown only once.
  """
  row = _audited(request, await _own_calendar(request, session, caller, collection_id))
  token = await free_busy_links.switch_on(session, row)
  return FreeBusyLinkOut(enabled=True, created_at=utcnow(), url=f'{public_base(request)}{free_busy.PREFIX}{token}.ifb')


@router.delete('/{collection_id}/free-busy-link', status_code=204)
async def delete_free_busy_link(collection_id: uuid.UUID, request: fastapi.Request, session: DbSession, caller: CurrentCaller) -> None:
  """Switch the free/busy address of an own calendar off; it stops working at once.

  Args:
    collection_id: The calendar.
    request: The current request.
    session: The database session.
    caller: The caller.
  """
  await free_busy_links.switch_off(session, _audited(request, await _own_calendar(request, session, caller, collection_id)))


# --- import and export --------------------------------------------------------------------------------------------------


@router.get('/{collection_id}/export', response_class=fastapi.Response)
async def export_collection(collection_id: uuid.UUID, request: fastapi.Request, session: DbSession, caller: CurrentCaller) -> fastapi.Response:
  """Download everything as one `.ics` or `.vcf` file.

  Args:
    collection_id: The collection.
    request: The current request.
    session: The database session.
    caller: The caller.

  Returns:
    The file.
  """
  row, mask = await collection_of(session, caller, collection_id)
  media_type, suffix = ('text/vcard', 'vcf') if row.kind == CollectionKind.ADDRESSBOOK else ('text/calendar', 'ics')
  name = principal_service.slugify(row.display_name)
  headers = {'Content-Disposition': f'attachment; filename="{name}.{suffix}"'}
  body = transfer.export(app_state.database(request), row, details=access.sees_details(caller, row, mask))
  return fastapi.responses.StreamingResponse(body, media_type=f'{media_type}; charset=utf-8', headers=headers)


@router.post('/{collection_id}/import')
async def import_collection(collection_id: uuid.UUID, request: fastapi.Request, session: DbSession, caller: CurrentCaller) -> ImportResult:
  """Import a `.ics` or `.vcf` file (the request body); entries with a known UID are replaced, no invitations are sent.

  Args:
    collection_id: The collection.
    request: The current request.
    session: The database session.
    caller: The caller.

  Returns:
    What was imported.

  Raises:
    DavError: 422 if the file cannot be read.
  """
  row, mask = await collection_of(session, caller, collection_id, Privilege.BIND)
  _audited(request, row)
  try:
    text = (await request.body()).decode('utf-8-sig')
  except UnicodeDecodeError as exc:
    raise DavError(422, 'the file is not UTF-8') from exc
  parts = await compute.run(transfer.split, row.kind, text)
  settings = app_state.settings(request).dav
  seq = await items.lock_collection(session, row)
  await locks.check_everything(session, row)
  usage = await quotas.usage(session, row.owner_id, settings)
  existing = {line[0]: line[1] for line in (await session.execute(sa.select(Item.uid, Item.id).where(Item.collection_id == row.id))).all()}
  suffix = 'vcf' if row.kind == CollectionKind.ADDRESSBOOK else 'ics'
  details = access.sees_details(caller, row, mask)
  result = ImportResult(created=0, updated=0, failed=0, problems=[])
  for part in parts:
    known = await session.get(Item, existing[part.uid]) if part.uid in existing else None
    hidden = known is not None and not details and row.kind == CollectionKind.CALENDAR and retrieval.is_private(ical.parse_tree(known.data))
    if known is not None and (hidden or not mask & Privilege.WRITE_CONTENT):  # as with PUT: hidden details would be lost
      result.failed += 1
      continue
    try:
      async with session.begin_nested():
        stored = await items.store(
          session, row, known.name if known is not None else f'{uuid.uuid4()}.{suffix}', part.data, seq=seq, settings=settings, existing=known, usage=usage
        )
    except DavError as exc:
      result.failed += 1
      if len(result.problems) < 50:
        result.problems.append(ImportProblem(uid=part.uid[:200], message=exc.message))
      continue
    existing[part.uid] = stored.id
    if known is None:
      result.created += 1
    else:
      result.updated += 1
  request.state.audit_details = result.model_dump(exclude={'problems'})
  return result
