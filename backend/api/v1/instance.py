"""What the web UI needs to know about this instance, and numbers for the administration."""

from typing import Annotated

import fastapi
import pydantic
import sqlalchemy as sa

from backend import __version__
from backend.api import state as app_state
from backend.api.v1.principals import public_base
from backend.auth.permissions import GlobalPermission
from backend.auth.principal import CurrentPrincipal, Principal, require
from backend.dav import urls
from backend.db.engine import DbSession
from backend.db.models import Collection, CollectionKind, DavPrincipal, DavPrincipalKind, Group, Item, User, UserStatus

router = fastapi.APIRouter(tags=['instance'])

Admin = Annotated[Principal, fastapi.Depends(require(GlobalPermission.ADMIN))]


class Instance(pydantic.BaseModel):
  """Facts about this instance.

  Attributes:
    version: horae version.
    dav_url: Address to enter in CalDAV and CardDAV clients (from `server.public_url`, else the request).
    account_password: Clients may use the account password; otherwise they need an app password.
    auto_schedule: Invitations are delivered between local users.
    max_import_mb: Largest file for an import.
    public_free_busy: Owners may publish the busy times of a calendar.
  """

  version: str
  dav_url: str
  account_password: bool
  auto_schedule: bool
  max_import_mb: int
  public_free_busy: bool


class Statistics(pydantic.BaseModel):
  """Numbers for the administration.

  Attributes:
    users: Active users.
    blocked_users: Blocked users.
    groups: Groups.
    resources: Rooms and resources.
    calendars: Calendars.
    addressbooks: Address books.
    events: Stored events (a series counts once).
    tasks: Stored tasks.
    contacts: Stored contacts.
  """

  users: int
  blocked_users: int
  groups: int
  resources: int
  calendars: int
  addressbooks: int
  events: int
  tasks: int
  contacts: int


@router.get('/instance')
async def instance(request: fastapi.Request, _principal: CurrentPrincipal) -> Instance:
  """Facts about this instance (only for signed-in users, like everything but the login).

  Args:
    request: The current request.
    _principal: The caller.

  Returns:
    The facts.
  """
  settings = app_state.settings(request)
  return Instance(
    version=__version__,
    dav_url=f'{public_base(request)}{urls.ROOT}',
    account_password=settings.dav.allow_account_password,
    auto_schedule=settings.dav.auto_schedule,
    max_import_mb=settings.limits.max_import_mb,
    public_free_busy=settings.dav.public_free_busy,
  )


@router.get('/statistics')
async def statistics(session: DbSession, _admin: Admin) -> Statistics:
  """How much is stored.

  Args:
    session: The database session.
    _admin: Requires admin.

  Returns:
    The numbers.
  """

  async def count(model: type[User | Group | DavPrincipal | Collection | Item], *conditions: sa.ColumnElement[bool]) -> int:
    return await session.scalar(sa.select(sa.func.count()).select_from(model).where(*conditions)) or 0

  return Statistics(
    users=await count(User, User.status == UserStatus.ACTIVE),
    blocked_users=await count(User, User.status != UserStatus.ACTIVE),
    groups=await count(Group),
    resources=await count(DavPrincipal, DavPrincipal.kind.in_((DavPrincipalKind.ROOM, DavPrincipalKind.RESOURCE))),
    calendars=await count(Collection, Collection.kind == CollectionKind.CALENDAR),
    addressbooks=await count(Collection, Collection.kind == CollectionKind.ADDRESSBOOK),
    events=await count(Item, Item.component == 'VEVENT', Item.collection_id.in_(sa.select(Collection.id).where(Collection.kind == CollectionKind.CALENDAR))),
    tasks=await count(Item, Item.component == 'VTODO'),
    contacts=await count(Item, Item.component == 'VCARD'),
  )
