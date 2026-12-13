"""Principals: people, groups, rooms and resources to share with and to invite; rooms and resources are managed here."""

import uuid
from typing import Annotated

import fastapi
import pydantic
import sqlalchemy as sa

from backend.api import state as app_state
from backend.api.problems import Problem
from backend.api.v1.access import RESOURCE_KINDS, CurrentCaller, manages
from backend.api.v1.schemas import Description, Email, Identifier, Name, Strict
from backend.auth.permissions import GlobalPermission
from backend.auth.principal import CurrentPrincipal, Principal, require
from backend.dav import urls
from backend.dav.errors import DavError
from backend.dav.privileges import LEVEL_PRIVILEGES, AccessLevel, Privilege, level_of, minimal_tags_of
from backend.db.engine import DbSession
from backend.db.models import BookingPolicy, Collection, CollectionKind, DavPrincipal, DavPrincipalKind, Grant, GranteeKind
from backend.services import access, collections
from backend.services import principals as principal_service

router = fastapi.APIRouter(prefix='/principals', tags=['principals'])

ResourceManager = Annotated[Principal, fastapi.Depends(require(GlobalPermission.RESOURCE_MANAGE))]


class PrincipalOut(pydantic.BaseModel):
  """A principal.

  Attributes:
    id: The principal.
    name: URL segment.
    kind: What it stands for.
    display_name: Display name.
    description: What it is for.
    email: Address to invite it.
    booking_policy: Automatic answers to invitations.
    url: Its DAV URL (path).
  """

  id: uuid.UUID
  name: str
  kind: DavPrincipalKind
  display_name: str
  description: str
  email: str | None
  booking_policy: BookingPolicy
  url: str

  @classmethod
  def of(cls, row: DavPrincipal) -> 'PrincipalOut':
    """Build from a model.

    Args:
      row: The principal.

    Returns:
      The API representation.
    """
    return cls(
      id=row.id,
      name=row.name,
      kind=row.kind,
      display_name=row.display_name,
      description=row.description,
      email=row.email,
      booking_policy=row.booking_policy,
      url=urls.principal_url(row),
    )


class MyPrincipal(PrincipalOut):
  """The caller's own principal.

  Attributes:
    calendar_home: DAV URL of the calendar home (path).
    addressbook_home: DAV URL of the address book home (path).
    default_calendar_id: Where invitations are stored.
    groups: Groups the caller belongs to.
  """

  calendar_home: str
  addressbook_home: str
  default_calendar_id: uuid.UUID | None
  groups: list[PrincipalOut]


class MyPrincipalUpdate(Strict):
  """Own scheduling settings.

  Attributes:
    default_calendar_id: Where invitations are stored.
    booking_policy: Automatic answers to invitations.
  """

  default_calendar_id: uuid.UUID | None = None
  booking_policy: BookingPolicy | None = None


class ResourceCreate(Strict):
  """A new room or resource.

  Attributes:
    kind: Room or resource.
    name: URL segment.
    display_name: Display name.
    description: What it is, how many seats, ...
    email: Address to invite it (needs no mailbox).
    booking_policy: How invitations are answered.
  """

  kind: DavPrincipalKind
  name: Identifier
  display_name: Name
  description: Description = ''
  email: Email
  booking_policy: BookingPolicy = BookingPolicy.ACCEPT_FREE


class ResourceUpdate(Strict):
  """Partial update of a room or resource.

  Attributes:
    display_name: Display name.
    description: Description.
    email: Address to invite it.
    booking_policy: How invitations are answered.
  """

  display_name: Name | None = None
  description: Description | None = None
  email: Email | None = None
  booking_policy: BookingPolicy | None = None


class GrantOut(pydantic.BaseModel):
  """What somebody may do.

  Attributes:
    id: The grant.
    grantee_kind: Whom it is for.
    grantee: The principal of a `principal` grant.
    level: The sharing level.
    privileges: The WebDAV privileges behind it.
    inherited: It comes from a grant on everything the owner has.
  """

  id: uuid.UUID
  grantee_kind: GranteeKind
  grantee: PrincipalOut | None
  level: AccessLevel
  privileges: list[str]
  inherited: bool = False

  @classmethod
  def of(cls, row: Grant, *, inherited: bool = False) -> 'GrantOut':
    """Build from a model.

    Args:
      row: The grant.
      inherited: It is a grant on the owner.

    Returns:
      The API representation.
    """
    return cls(
      id=row.id,
      grantee_kind=row.grantee_kind,
      grantee=PrincipalOut.of(row.grantee) if row.grantee is not None else None,
      level=level_of(row.mask & ~Privilege.SCHEDULE_DELIVER | (row.mask & Privilege.QUERY_FREEBUSY)) if row.mask != Privilege.ALL else AccessLevel.MANAGE,
      privileges=[tag.rpartition('}')[2] for tag in minimal_tags_of(row.mask)],
      inherited=inherited,
    )


class GrantSet(Strict):
  """Give somebody access (replaces what they had).

  Attributes:
    grantee_kind: Whom the grant is for.
    grantee_id: The principal of a `principal` grant.
    level: The sharing level.
  """

  grantee_kind: GranteeKind = GranteeKind.PRINCIPAL
  grantee_id: uuid.UUID | None = None
  level: AccessLevel


async def apply_grant(session: DbSession, scope: Collection | DavPrincipal, body: GrantSet) -> GrantOut:
  """Share a collection, or everything a principal owns.

  Args:
    session: The database session.
    scope: What is shared.
    body: With whom and how.

  Returns:
    The grant.

  Raises:
    Problem: 422 for combinations that make no sense.
  """
  if body.level == AccessLevel.CUSTOM:
    raise Problem(422, 'Validation failed', 'custom privileges can only be set by a DAV client')
  if body.level == AccessLevel.FREE_BUSY and isinstance(scope, Collection) and scope.kind == CollectionKind.ADDRESSBOOK:
    raise Problem(422, 'Validation failed', 'an address book has no busy times')
  if (body.grantee_kind == GranteeKind.PRINCIPAL) != (body.grantee_id is not None):
    raise Problem(422, 'Validation failed', 'grantee_id is needed for principals, and only for them')
  grantee = await principal_service.get(session, body.grantee_id) if body.grantee_id is not None else None
  owner_id = scope.owner_id if isinstance(scope, Collection) else scope.id
  if grantee is not None and grantee.id == owner_id and grantee.kind != DavPrincipalKind.GROUP:
    raise Problem(422, 'Validation failed', 'the owner has all rights already')
  mask = LEVEL_PRIVILEGES[body.level]
  if isinstance(scope, DavPrincipal):
    # a grant on the owner also decides who may send invitations; sharing must not take that away
    existing = [row for row in await collections.grants_on(session, scope) if row.grantee_kind == body.grantee_kind and row.grantee_id == body.grantee_id]
    mask |= next((row.mask & Privilege.SCHEDULE_DELIVER for row in existing), Privilege.NONE)
  row = await collections.set_grant(session, scope, body.grantee_kind, grantee, mask)
  if row is None:
    raise Problem(422, 'Validation failed', 'nothing was granted')
  return GrantOut.of(row)


@router.get('')
async def search_principals(
  session: DbSession,
  _principal: CurrentPrincipal,
  q: Annotated[str, fastapi.Query(max_length=200)] = '',
  kind: Annotated[list[DavPrincipalKind] | None, fastapi.Query()] = None,
  limit: Annotated[int, fastapi.Query(ge=1, le=200)] = 50,
) -> list[PrincipalOut]:
  """Find people, groups, rooms and resources to share with or to invite.

  Args:
    session: The database session.
    _principal: Anyone who is signed in.
    q: Part of the name or address.
    kind: Only these kinds.
    limit: Most results.

  Returns:
    The principals, by name.
  """
  query = sa.select(DavPrincipal)
  if q.strip():
    needle = q.strip().lower()
    conditions = [sa.func.lower(column).contains(needle, autoescape=True) for column in (DavPrincipal.display_name, DavPrincipal.name, DavPrincipal.email)]
    query = query.where(sa.or_(*conditions))
  if kind is not None and len(kind) > 0:
    query = query.where(DavPrincipal.kind.in_(kind))
  rows = (await session.scalars(query.order_by(sa.func.lower(DavPrincipal.display_name), DavPrincipal.id).limit(limit))).all()
  return [PrincipalOut.of(row) for row in rows]


async def _mine(session: DbSession, caller: CurrentCaller) -> MyPrincipal:
  row = caller.principal
  calendar = await collections.default_calendar(session, row)
  return MyPrincipal(
    **PrincipalOut.of(row).model_dump(),
    calendar_home=urls.home_url(row, CollectionKind.CALENDAR),
    addressbook_home=urls.home_url(row, CollectionKind.ADDRESSBOOK),
    default_calendar_id=calendar.id if calendar is not None else None,
    groups=[PrincipalOut.of(group) for group in await access.group_principals(session, row)],
  )


@router.get('/me')
async def my_principal(session: DbSession, caller: CurrentCaller) -> MyPrincipal:
  """The caller's own principal.

  Args:
    session: The database session.
    caller: The caller.

  Returns:
    The principal with its homes.
  """
  return await _mine(session, caller)


@router.patch('/me')
async def update_my_principal(body: MyPrincipalUpdate, session: DbSession, caller: CurrentCaller) -> MyPrincipal:
  """Change the own scheduling settings.

  Args:
    body: The changes.
    session: The database session.
    caller: The caller.

  Returns:
    The principal.

  Raises:
    DavError: 422 unless the calendar is an own one for events.
  """
  row = caller.principal
  if body.default_calendar_id is not None:
    calendar = await collections.get(session, body.default_calendar_id)
    if calendar.owner_id != row.id or calendar.kind != CollectionKind.CALENDAR or 'VEVENT' not in calendar.components:
      raise DavError(422, 'invitations can only be stored in an own calendar for events')
    row.default_calendar_id = calendar.id
  if body.booking_policy is not None:
    row.booking_policy = body.booking_policy
  await session.flush()
  return await _mine(session, caller)


async def _resource(request: fastapi.Request, session: DbSession, principal_id: uuid.UUID) -> DavPrincipal:
  row = await principal_service.get(session, principal_id)
  if row.kind not in RESOURCE_KINDS:
    raise Problem(404, 'Resource not found')
  request.state.audit_target = ('principal', str(row.id), row.display_name)
  return row


@router.post('', status_code=201)
async def create_resource(body: ResourceCreate, request: fastapi.Request, session: DbSession, _actor: ResourceManager) -> PrincipalOut:
  """Create a room or a resource, with a calendar for its bookings.

  Args:
    body: The resource.
    request: The current request.
    session: The database session.
    _actor: A resource manager.

  Returns:
    The principal.
  """
  row = await principal_service.create_resource(
    session,
    kind=body.kind,
    name=body.name,
    display_name=body.display_name,
    description=body.description,
    email=body.email,
    booking_policy=body.booking_policy,
  )
  # people who plan a meeting see when the room is taken, and by default also what for
  level = LEVEL_PRIVILEGES[AccessLevel.FREE_BUSY] | Privilege.SCHEDULE_DELIVER
  await collections.set_grant(session, row, GranteeKind.AUTHENTICATED, None, level)
  request.state.audit_target = ('principal', str(row.id), row.display_name)
  return PrincipalOut.of(row)


@router.patch('/{principal_id}')
async def update_resource(principal_id: uuid.UUID, body: ResourceUpdate, request: fastapi.Request, session: DbSession, _actor: ResourceManager) -> PrincipalOut:
  """Change a room or a resource.

  Args:
    principal_id: The principal.
    body: The changes.
    request: The current request.
    session: The database session.
    _actor: A resource manager.

  Returns:
    The principal.
  """
  row = await _resource(request, session, principal_id)
  changed = await principal_service.update_resource(
    session, row, display_name=body.display_name, description=body.description, email=body.email, booking_policy=body.booking_policy
  )
  return PrincipalOut.of(changed)


@router.delete('/{principal_id}', status_code=204)
async def delete_resource(principal_id: uuid.UUID, request: fastapi.Request, session: DbSession, _actor: ResourceManager) -> None:
  """Delete a room or a resource with its calendar.

  Args:
    principal_id: The principal.
    request: The current request.
    session: The database session.
    _actor: A resource manager.
  """
  await session.delete(await _resource(request, session, principal_id))


# --- access to everything a principal owns ------------------------------------------------------------------------------


async def _delegating(
  request: fastapi.Request, session: DbSession, caller: CurrentCaller, principal: CurrentPrincipal, principal_id: uuid.UUID
) -> DavPrincipal:
  row = await principal_service.get(session, principal_id)
  if not manages(principal, row) and not await access.privileges_on_owner(session, caller, row) & Privilege.WRITE_ACL:
    raise DavError(403, 'permission denied')
  request.state.audit_target = ('principal', str(row.id), row.display_name)
  return row


@router.get('/{principal_id}/grants')
async def list_grants(
  principal_id: uuid.UUID, request: fastapi.Request, session: DbSession, caller: CurrentCaller, principal: CurrentPrincipal
) -> list[GrantOut]:
  """Who may access everything a principal owns.

  Args:
    principal_id: The principal.
    request: The current request.
    session: The database session.
    caller: The caller.
    principal: The caller's account.

  Returns:
    The grants.
  """
  row = await _delegating(request, session, caller, principal, principal_id)
  return [GrantOut.of(grant) for grant in await collections.grants_on(session, row)]


@router.put('/{principal_id}/grants')
async def put_grant(
  *, principal_id: uuid.UUID, body: GrantSet, request: fastapi.Request, session: DbSession, caller: CurrentCaller, principal: CurrentPrincipal
) -> GrantOut:
  """Give somebody access to everything a principal owns, now and later.

  Args:
    principal_id: The principal.
    body: With whom and how.
    request: The current request.
    session: The database session.
    caller: The caller.
    principal: The caller's account.

  Returns:
    The grant.
  """
  row = await _delegating(request, session, caller, principal, principal_id)
  request.state.audit_details = {'grantee': str(body.grantee_id or body.grantee_kind.value), 'level': body.level.value}
  return await apply_grant(session, row, body)


@router.delete('/{principal_id}/grants/{grant_id}', status_code=204)
async def delete_grant(
  *, principal_id: uuid.UUID, grant_id: uuid.UUID, request: fastapi.Request, session: DbSession, caller: CurrentCaller, principal: CurrentPrincipal
) -> None:
  """Withdraw access.

  Args:
    principal_id: The principal.
    grant_id: The grant.
    request: The current request.
    session: The database session.
    caller: The caller.
    principal: The caller's account.
  """
  row = await _delegating(request, session, caller, principal, principal_id)
  await remove_grant(session, row, grant_id)


async def remove_grant(session: DbSession, scope: Collection | DavPrincipal, grant_id: uuid.UUID) -> None:
  """Delete a grant of a scope.

  Whoever could send invitations to a principal still can: that part of a grant stays unless it is all there is.

  Args:
    session: The database session.
    scope: The collection or the owner.
    grant_id: The grant.

  Raises:
    Problem: 404 if it is not a grant on this scope.
  """
  grant = next((row for row in await collections.grants_on(session, scope) if row.id == grant_id), None)
  if grant is None:
    raise Problem(404, 'Grant not found')
  if isinstance(scope, DavPrincipal) and grant.mask & Privilege.DELIVER_INVITE and grant.mask & ~Privilege.SCHEDULE_DELIVER:
    grant.privileges = int(Privilege.SCHEDULE_DELIVER)
    await session.flush()
    return
  await session.delete(grant)


def public_base(request: fastapi.Request) -> str:
  """External base URL without a trailing slash.

  Args:
    request: The current request.

  Returns:
    `server.public_url`, else the base of the request URL.
  """
  return (app_state.settings(request).server.public_url or str(request.base_url)).rstrip('/')
