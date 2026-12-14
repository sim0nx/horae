"""Live properties of every resource, and reading and writing properties in general."""

import dataclasses
import datetime as dt
import re
from collections.abc import Awaitable, Callable, Iterable

import sqlalchemy as sa

from backend.dav import content, resources, urls, xml
from backend.dav.context import Context, quoted
from backend.dav.errors import DavError
from backend.dav.privileges import PRIVILEGE_TREE, Privilege, PrivilegeNode, minimal_tags_of, tags_of
from backend.dav.resources import Resource, ResourceKind
from backend.dav.xml import Element, PropStat, apple, cal, calserver, card, dav, element, href
from backend.db.models import Binding, Collection, CollectionKind, DavPrincipal, DavPrincipalKind, DeadProperty, Grant, GroupMember, Lock
from backend.ical import calendar as ical
from backend.ical import times, vcard
from backend.ical.filters import COLLATIONS
from backend.services import access, collections, items, quotas

Getter = Callable[[Context, Resource], Awaitable[Element | None]]
Setter = Callable[[Context, Resource, Element | None], Awaitable[None]]

CUTYPES = {
  DavPrincipalKind.INDIVIDUAL: 'INDIVIDUAL',
  DavPrincipalKind.GROUP: 'GROUP',
  DavPrincipalKind.RESOURCE: 'RESOURCE',
  DavPrincipalKind.ROOM: 'ROOM',
  DavPrincipalKind.SERVICE: 'UNKNOWN',
}
CALENDAR_REPORTS = (cal('calendar-query'), cal('calendar-multiget'), cal('free-busy-query'))
CARD_REPORTS = (card('addressbook-query'), card('addressbook-multiget'))
COMMON_REPORTS = (
  dav('expand-property'),
  dav('principal-match'),
  dav('principal-property-search'),
  dav('principal-search-property-set'),
  dav('acl-principal-prop-set'),
)


@dataclasses.dataclass(frozen=True, slots=True)
class LiveProperty:
  """A property computed by the server.

  Attributes:
    get: Returns the property element, or None where it is not defined.
    set: Changes it (None removes it); without a setter it is protected.
    in_allprop: Part of `DAV:allprop` (only the RFC 4918 properties are, see RFC 3744 §5 and RFC 4791 §5.2).
  """

  get: Getter
  set: Setter | None = None
  in_allprop: bool = False


MAX_REQUESTED = 500
LIVE: dict[str, LiveProperty] = {}


def _live(tag: str, *, in_allprop: bool = False) -> Callable[[Getter], Getter]:
  def register(get: Getter) -> Getter:
    LIVE[tag] = LiveProperty(get, None, in_allprop)
    return get

  return register


def _setter(tag: str) -> Callable[[Setter], Setter]:
  def register(change: Setter) -> Setter:
    LIVE[tag] = dataclasses.replace(LIVE[tag], set=change)
    return change

  return register


# --- RFC 4918 -----------------------------------------------------------------------------------------------------------


@_live(dav('resourcetype'), in_allprop=True)
async def _resourcetype(_ctx: Context, resource: Resource) -> Element | None:
  types = []
  if resource.kind != ResourceKind.ITEM:
    types.append(dav('collection'))
  if resource.kind == ResourceKind.PRINCIPAL:
    types.append(dav('principal'))
  if resource.kind == ResourceKind.COLLECTION and resource.collection is not None:
    types.append(
      {
        CollectionKind.CALENDAR: cal('calendar'),
        CollectionKind.ADDRESSBOOK: card('addressbook'),
        CollectionKind.INBOX: cal('schedule-inbox'),
        CollectionKind.OUTBOX: cal('schedule-outbox'),
      }[resource.collection.kind]
    )
  return element(dav('resourcetype'), *(element(tag) for tag in types))


@_live(dav('displayname'), in_allprop=True)
async def _displayname(_ctx: Context, resource: Resource) -> Element | None:
  text = None
  if resource.kind == ResourceKind.ITEM:
    return None
  if resource.collection is not None:
    text = (resource.binding.display_name if resource.binding is not None else None) or resource.collection.display_name
  elif resource.principal is not None:
    text = resource.principal.display_name
  return element(dav('displayname'), text=text) if text is not None else None


@_setter(dav('displayname'))
async def _set_displayname(_ctx: Context, resource: Resource, value: Element | None) -> None:
  if resource.kind != ResourceKind.COLLECTION or resource.collection is None:
    raise DavError(403, 'protected property', dav('cannot-modify-protected-property'))
  text = xml.text_of(value)[:200]
  if resource.binding is not None:
    resource.binding.display_name = text or None
  else:
    resource.collection.display_name = text or resource.collection.name


@_live(dav('getetag'), in_allprop=True)
async def _getetag(ctx: Context, resource: Resource) -> Element | None:
  return element(dav('getetag'), text=quoted(await ctx.etag(resource))) if resource.item is not None else None


@_live(dav('getcontenttype'), in_allprop=True)
async def _getcontenttype(_ctx: Context, resource: Resource) -> Element | None:
  return element(dav('getcontenttype'), text=content.media_type(resource)) if resource.item is not None else None


@_live(dav('getcontentlength'), in_allprop=True)
async def _getcontentlength(ctx: Context, resource: Resource) -> Element | None:
  if resource.item is None:
    return None
  return element(dav('getcontentlength'), text=str(len((await content.load(ctx, resource)).text.encode())))


def http_date(value: dt.datetime) -> str:
  """An HTTP date (RFC 9110 §5.6.7).

  Args:
    value: The time.

  Returns:
    E.g. `Thu, 01 Jan 2026 00:00:00 GMT`.
  """
  value = value.astimezone(dt.UTC)
  day = ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun')[value.weekday()]
  month = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')[value.month - 1]
  return f'{day}, {value.day:02} {month} {value.year} {value:%H:%M:%S} GMT'


def _timestamps(resource: Resource) -> tuple[dt.datetime, dt.datetime] | None:
  row = resource.item or resource.collection or resource.principal
  return (row.created_at, row.updated_at) if row is not None and resource.kind != ResourceKind.HOME else None


@_live(dav('getlastmodified'), in_allprop=True)
async def _getlastmodified(_ctx: Context, resource: Resource) -> Element | None:
  found = _timestamps(resource)
  return element(dav('getlastmodified'), text=http_date(found[1])) if found is not None else None


@_live(dav('creationdate'), in_allprop=True)
async def _creationdate(_ctx: Context, resource: Resource) -> Element | None:
  found = _timestamps(resource)
  return element(dav('creationdate'), text=found[0].strftime('%Y-%m-%dT%H:%M:%SZ')) if found is not None else None


def _is_lockable(resource: Resource) -> bool:
  return resource.kind in {ResourceKind.COLLECTION, ResourceKind.ITEM}


@_live(dav('supportedlock'), in_allprop=True)
async def _supportedlock(_ctx: Context, resource: Resource) -> Element | None:
  if not _is_lockable(resource):
    return element(dav('supportedlock'))
  entries = [
    element(dav('lockentry'), element(dav('lockscope'), element(dav(scope))), element(dav('locktype'), element(dav('write'))))
    for scope in ('exclusive', 'shared')
  ]
  return element(dav('supportedlock'), *entries)


def active_lock(lock: Lock, root: str, now: dt.datetime) -> Element:
  """A `DAV:activelock`.

  Args:
    lock: The lock.
    root: URL of the locked resource.
    now: Current time.

  Returns:
    The element.
  """
  node = element(
    dav('activelock'),
    element(dav('locktype'), element(dav('write'))),
    element(dav('lockscope'), element(dav('exclusive' if lock.exclusive else 'shared'))),
    element(dav('depth'), text='infinity' if lock.infinite else '0'),
  )
  if lock.owner_xml:
    node.append(xml.parse_fragment(lock.owner_xml))
  node.append(element(dav('timeout'), text=f'Second-{max(int((lock.expires_at - now).total_seconds()), 0)}'))
  node.append(element(dav('locktoken'), href(lock.token)))
  node.append(element(dav('lockroot'), href(root)))
  return node


@_live(dav('lockdiscovery'), in_allprop=True)
async def _lockdiscovery(ctx: Context, resource: Resource) -> Element | None:
  from backend.db.base import utcnow  # noqa: PLC0415  # only here

  node = element(dav('lockdiscovery'))
  for lock in await ctx.active_locks(resource):
    root = resource.url if lock.item_name is not None or resource.kind == ResourceKind.COLLECTION else resource.url.rpartition('/')[0] + '/'
    node.append(active_lock(lock, root, utcnow()))
  return node


# --- RFC 3744, RFC 5397 -------------------------------------------------------------------------------------------------


@_live(dav('current-user-principal'))
async def _current_user_principal(ctx: Context, _resource: Resource) -> Element | None:
  return element(dav('current-user-principal'), href(urls.principal_url(ctx.caller.principal)))


@_live(dav('principal-collection-set'))
async def _principal_collection_set(_ctx: Context, _resource: Resource) -> Element | None:
  return element(dav('principal-collection-set'), href(urls.PRINCIPALS))


@_live(dav('principal-URL'))
async def _principal_url(_ctx: Context, resource: Resource) -> Element | None:
  if resource.kind != ResourceKind.PRINCIPAL or resource.principal is None:
    return None
  return element(dav('principal-URL'), href(urls.principal_url(resource.principal)))


@_live(dav('alternate-URI-set'))
async def _alternate_uri_set(_ctx: Context, resource: Resource) -> Element | None:
  return element(dav('alternate-URI-set')) if resource.kind == ResourceKind.PRINCIPAL else None


@_live(dav('owner'))
async def _owner(_ctx: Context, resource: Resource) -> Element | None:
  owner = resource.owner
  return element(dav('owner'), href(urls.principal_url(owner))) if owner is not None else None


@_live(dav('group-member-set'))
async def _group_member_set(ctx: Context, resource: Resource) -> Element | None:
  if resource.kind != ResourceKind.PRINCIPAL or resource.principal is None or resource.principal.group_id is None:
    return element(dav('group-member-set')) if resource.kind == ResourceKind.PRINCIPAL else None
  query = (
    sa.select(DavPrincipal)
    .join(GroupMember, sa.or_(GroupMember.user_id == DavPrincipal.user_id, GroupMember.service_account_id == DavPrincipal.service_account_id))
    .where(GroupMember.group_id == resource.principal.group_id)
    .order_by(DavPrincipal.name)
  )
  return element(dav('group-member-set'), *(href(urls.principal_url(row)) for row in (await ctx.session.scalars(query)).all()))


@_live(dav('group-membership'))
async def _group_membership(ctx: Context, resource: Resource) -> Element | None:
  if resource.kind != ResourceKind.PRINCIPAL or resource.principal is None:
    return None
  groups = await access.group_principals(ctx.session, resource.principal)
  return element(dav('group-membership'), *(href(urls.principal_url(group)) for group in groups))


@_live(dav('current-user-privilege-set'))
async def _current_user_privilege_set(ctx: Context, resource: Resource) -> Element | None:
  mask = await ctx.privileges(resource)
  if not mask & Privilege.READ_PRIVILEGES:
    raise ctx.denied(resource, Privilege.READ_PRIVILEGES)
  if mask != Privilege.ALL and resource.collection is not None and resource.collection.kind not in collections.SCHEDULING_KINDS:
    mask &= ~(Privilege.SCHEDULE_DELIVER | Privilege.SCHEDULE_SEND)  # RFC 6638 §6: they only mean something on inbox and outbox
  return element(dav('current-user-privilege-set'), *(element(dav('privilege'), element(tag)) for tag in tags_of(mask)))


def _supported_privilege(node: PrivilegeNode) -> Element:
  description = element(dav('description'), text=node.description)
  description.set('{http://www.w3.org/XML/1998/namespace}lang', 'en')
  return element(
    dav('supported-privilege'), element(dav('privilege'), element(node.tag)), description, *(_supported_privilege(child) for child in node.children)
  )


@_live(dav('supported-privilege-set'))
async def _supported_privilege_set(_ctx: Context, _resource: Resource) -> Element | None:
  return element(dav('supported-privilege-set'), _supported_privilege(PRIVILEGE_TREE))


@_live(dav('acl-restrictions'))
async def _acl_restrictions(_ctx: Context, _resource: Resource) -> Element | None:
  return element(dav('acl-restrictions'), element(dav('grant-only')), element(dav('no-invert')))


@_live(dav('inherited-acl-set'))
async def _inherited_acl_set(_ctx: Context, resource: Resource) -> Element | None:
  return element(dav('inherited-acl-set')) if resource.owner is not None else None


def _ace(principal: Element, mask: Privilege, *, protected: bool = False, inherited: str | None = None) -> Element:
  grant = element(dav('grant'), *(element(dav('privilege'), element(tag)) for tag in minimal_tags_of(mask)))
  node = element(dav('ace'), element(dav('principal'), principal), grant)
  if protected:
    node.append(element(dav('protected')))
  if inherited is not None:
    node.append(element(dav('inherited'), href(inherited)))
  return node


def grantee_element(grant: Grant) -> Element:
  """The content of `DAV:principal` in an ACE.

  Args:
    grant: The grant.

  Returns:
    `DAV:href` or `DAV:authenticated`.
  """
  if grant.grantee is not None:
    return href(urls.principal_url(grant.grantee))
  return element(dav('authenticated'))


@_live(dav('acl'))
async def _acl(ctx: Context, resource: Resource) -> Element | None:
  owner = resource.owner
  if owner is None:
    return None
  if not await ctx.privileges(resource) & Privilege.READ_ACL:
    raise ctx.denied(resource, Privilege.READ_ACL)
  node = element(dav('acl'), _ace(element(dav('property'), element(dav('owner'))), Privilege.ALL, protected=True))
  collection = resource.collection
  if collection is not None:
    source = resources.own_collection(collection).url if resource.kind == ResourceKind.ITEM else None
    for grant in await collections.grants_on(ctx.session, collection):
      node.append(_ace(grantee_element(grant), grant.mask, inherited=source))
  inherited = urls.principal_url(owner) if resource.kind != ResourceKind.PRINCIPAL else None
  for grant in await collections.grants_on(ctx.session, owner):
    node.append(_ace(grantee_element(grant), grant.mask, inherited=inherited))
  return node


# --- RFC 3253, RFC 6578, RFC 5842, RFC 5995 -----------------------------------------------------------------------------


@_live(dav('supported-report-set'))
async def _supported_report_set(_ctx: Context, resource: Resource) -> Element | None:
  reports = list(COMMON_REPORTS)
  if resource.kind == ResourceKind.COLLECTION and resource.collection is not None and resource.collection.kind != CollectionKind.OUTBOX:
    reports.append(dav('sync-collection'))
  if resource.kind in {ResourceKind.COLLECTION, ResourceKind.ITEM} and resource.collection is not None:
    reports += CARD_REPORTS if resource.collection.kind == CollectionKind.ADDRESSBOOK else CALENDAR_REPORTS
  elif resource.kind == ResourceKind.HOME:
    reports += CARD_REPORTS if resource.home == CollectionKind.ADDRESSBOOK else CALENDAR_REPORTS
  return element(dav('supported-report-set'), *(element(dav('supported-report'), element(dav('report'), element(tag))) for tag in reports))


def _is_synced(resource: Resource) -> Collection | None:
  return resource.collection if resource.kind == ResourceKind.COLLECTION else None


@_live(dav('sync-token'))
async def _sync_token(_ctx: Context, resource: Resource) -> Element | None:
  collection = _is_synced(resource)
  return element(dav('sync-token'), text=items.sync_token(collection)) if collection is not None else None


@_live(calserver('getctag'))
async def _getctag(_ctx: Context, resource: Resource) -> Element | None:
  collection = _is_synced(resource)
  return element(calserver('getctag'), text=f'"{collection.sync_seq}"') if collection is not None else None


@_live(dav('resource-id'))
async def _resource_id(_ctx: Context, resource: Resource) -> Element | None:
  identity = resources.resource_id(resource)
  return element(dav('resource-id'), href(identity)) if identity is not None else None


@_live(dav('parent-set'))
async def _parent_set(ctx: Context, resource: Resource) -> Element | None:
  if resource.kind != ResourceKind.COLLECTION or resource.collection is None:
    return None
  own = resources.own_collection(resource.collection)
  parents = [(own.url, own.name)]
  query = sa.select(Binding).where(Binding.collection_id == resource.collection.id, Binding.principal_id == ctx.caller.principal.id)
  rows = (await ctx.session.scalars(query)).all()
  parents += [(urls.home_url(ctx.caller.principal, row.kind) + urls.quote(row.name) + '/', row.name) for row in rows]
  entries = [element(dav('parent'), href(url.rstrip('/').rpartition('/')[0] + '/'), element(dav('segment'), text=urls.quote(name))) for url, name in parents]
  return element(dav('parent-set'), *entries)


@_live(dav('add-member'))
async def _add_member(_ctx: Context, resource: Resource) -> Element | None:
  if resource.kind != ResourceKind.COLLECTION or resource.collection is None or resource.collection.kind in collections.SCHEDULING_KINDS:
    return None
  return element(dav('add-member'), href(f'{resource.url}?add-member'))


# --- CalDAV: principals and homes ---------------------------------------------------------------------------------------


def _principal_of(resource: Resource) -> DavPrincipal | None:
  return resource.principal if resource.kind == ResourceKind.PRINCIPAL else None


@_live(cal('calendar-home-set'))
async def _calendar_home_set(_ctx: Context, resource: Resource) -> Element | None:
  principal = _principal_of(resource)
  return element(cal('calendar-home-set'), href(urls.home_url(principal, CollectionKind.CALENDAR))) if principal is not None else None


@_live(card('addressbook-home-set'))
async def _addressbook_home_set(_ctx: Context, resource: Resource) -> Element | None:
  principal = _principal_of(resource)
  return element(card('addressbook-home-set'), href(urls.home_url(principal, CollectionKind.ADDRESSBOOK))) if principal is not None else None


@_live(cal('calendar-user-address-set'))
async def _calendar_user_address_set(_ctx: Context, resource: Resource) -> Element | None:
  principal = _principal_of(resource)
  if principal is None:
    return None
  addresses = [f'mailto:{principal.email}'] if principal.email is not None else []
  return element(cal('calendar-user-address-set'), *(href(address) for address in [*addresses, urls.principal_url(principal)]))


@_live(cal('calendar-user-type'))
async def _calendar_user_type(_ctx: Context, resource: Resource) -> Element | None:
  principal = _principal_of(resource)
  return element(cal('calendar-user-type'), text=CUTYPES[principal.kind]) if principal is not None else None


async def _scheduling_url(ctx: Context, resource: Resource, kind: CollectionKind, tag: str) -> Element | None:
  principal = _principal_of(resource)
  if principal is None or not ctx.settings.dav.auto_schedule:
    return None
  found = await collections.scheduling_collection(ctx.session, principal, kind)
  return element(tag, href(urls.collection_url(found))) if found is not None else None


@_live(cal('schedule-inbox-URL'))
async def _schedule_inbox_url(ctx: Context, resource: Resource) -> Element | None:
  return await _scheduling_url(ctx, resource, CollectionKind.INBOX, cal('schedule-inbox-URL'))


@_live(cal('schedule-outbox-URL'))
async def _schedule_outbox_url(ctx: Context, resource: Resource) -> Element | None:
  return await _scheduling_url(ctx, resource, CollectionKind.OUTBOX, cal('schedule-outbox-URL'))


def _own_kind(resource: Resource, *kinds: CollectionKind) -> Collection | None:
  collection = resource.collection
  return collection if resource.kind == ResourceKind.COLLECTION and collection is not None and collection.kind in kinds else None


@_live(cal('schedule-default-calendar-URL'))
async def _schedule_default_calendar_url(ctx: Context, resource: Resource) -> Element | None:
  inbox = _own_kind(resource, CollectionKind.INBOX)
  if inbox is None:
    return None
  calendar = await collections.default_calendar(ctx.session, inbox.owner)
  return element(cal('schedule-default-calendar-URL'), *([href(urls.collection_url(calendar))] if calendar is not None else []))


@_setter(cal('schedule-default-calendar-URL'))
async def _set_schedule_default_calendar_url(ctx: Context, resource: Resource, value: Element | None) -> None:
  inbox = _own_kind(resource, CollectionKind.INBOX)
  if inbox is None:
    raise DavError(403, 'protected property', dav('cannot-modify-protected-property'))
  link = xml.child(value, dav('href')) if value is not None else None
  if link is None:
    raise DavError(403, 'a default calendar is needed', cal('valid-schedule-default-calendar-URL'))
  target = await ctx.resolve(resources.path_of(xml.text_of(link)))
  calendar = _own_kind(target, CollectionKind.CALENDAR)
  if calendar is None or calendar.owner_id != inbox.owner_id:
    raise DavError(403, 'not a calendar of this principal', cal('valid-schedule-default-calendar-URL'))
  inbox.owner.default_calendar_id = calendar.id


# --- calendars and address books ----------------------------------------------------------------------------------------


def _text_property(tag: str, attribute: str, *kinds: CollectionKind) -> None:
  async def get(_ctx: Context, resource: Resource) -> Element | None:
    collection = _own_kind(resource, *kinds)
    value = getattr(collection, attribute) if collection is not None else None
    return element(tag, text=str(value)) if value not in {None, ''} else None

  async def change(_ctx: Context, resource: Resource, value: Element | None) -> None:
    collection = _own_kind(resource, *kinds)
    if collection is None or resource.binding is not None:
      raise DavError(403, 'not possible here', dav('cannot-modify-protected-property'))
    text = xml.text_of(value)
    if len(text) > quotas.MAX_PROPERTY_BYTES:
      raise quotas.exceeded('the property is too long')
    setattr(collection, attribute, text)

  LIVE[tag] = LiveProperty(get, change)


_text_property(cal('calendar-description'), 'description', CollectionKind.CALENDAR)
_text_property(card('addressbook-description'), 'description', CollectionKind.ADDRESSBOOK)


@_live(apple('calendar-color'))
async def _calendar_color(_ctx: Context, resource: Resource) -> Element | None:
  collection = _own_kind(resource, CollectionKind.CALENDAR, CollectionKind.ADDRESSBOOK)
  if collection is None:
    return None
  color = (resource.binding.color if resource.binding is not None else None) or collection.color
  return element(apple('calendar-color'), text=color) if color is not None else None


@_setter(apple('calendar-color'))
async def _set_calendar_color(_ctx: Context, resource: Resource, value: Element | None) -> None:
  color = collections.check_color(xml.text_of(value))
  if resource.binding is not None:
    resource.binding.color = color
  elif resource.collection is not None:
    resource.collection.color = color


@_live(apple('calendar-order'))
async def _calendar_order(_ctx: Context, resource: Resource) -> Element | None:
  collection = _own_kind(resource, CollectionKind.CALENDAR)
  return element(apple('calendar-order'), text=str(collection.sort_order)) if collection is not None else None


@_setter(apple('calendar-order'))
async def _set_calendar_order(_ctx: Context, resource: Resource, value: Element | None) -> None:
  text = xml.text_of(value) or '0'
  if not re.fullmatch(r'-?[0-9]{1,8}', text):
    raise DavError(409, 'the order is a number')
  if resource.binding is None and resource.collection is not None:
    resource.collection.sort_order = int(text)


@_live(cal('calendar-timezone'))
async def _calendar_timezone(_ctx: Context, resource: Resource) -> Element | None:
  collection = _own_kind(resource, CollectionKind.CALENDAR)
  return element(cal('calendar-timezone'), text=collection.timezone) if collection is not None and collection.timezone is not None else None


@_setter(cal('calendar-timezone'))
async def _set_calendar_timezone(_ctx: Context, resource: Resource, value: Element | None) -> None:
  collection = _own_kind(resource, CollectionKind.CALENDAR)
  if collection is None or resource.binding is not None:
    raise DavError(403, 'not possible here', dav('cannot-modify-protected-property'))
  collection.timezone = collections.check_timezone(xml.text_of(value))


def _calendar_availability(tag: str) -> None:
  # RFC 7953 §7.2.4, on the scheduling inbox; not in allprop. Apple's clients use the older name in the calendarserver
  # namespace, which means the same (SabreDAV maps it too)

  @_live(tag)
  async def get(_ctx: Context, resource: Resource) -> Element | None:
    inbox = _own_kind(resource, CollectionKind.INBOX)
    return element(tag, text=inbox.availability) if inbox is not None and inbox.availability is not None else None

  @_setter(tag)
  async def put(ctx: Context, resource: Resource, value: Element | None) -> None:
    inbox = _own_kind(resource, CollectionKind.INBOX)
    if inbox is None:
      raise DavError(403, 'not possible here', dav('cannot-modify-protected-property'))
    text = await collections.check_availability(xml.text_of(value) if value is not None else '', ctx.settings.dav)
    before = len(inbox.availability.encode()) if inbox.availability is not None else 0
    (await quotas.usage(ctx.session, inbox.owner_id, ctx.settings.dav)).add(size=(len(text.encode()) if text is not None else 0) - before)
    inbox.availability = text


_calendar_availability(cal('calendar-availability'))
_calendar_availability(calserver('calendar-availability'))


@_live(cal('schedule-calendar-transp'))
async def _schedule_calendar_transp(_ctx: Context, resource: Resource) -> Element | None:
  collection = _own_kind(resource, CollectionKind.CALENDAR)
  if collection is None:
    return None
  return element(cal('schedule-calendar-transp'), element(cal('transparent' if collection.transparent else 'opaque')))


@_setter(cal('schedule-calendar-transp'))
async def _set_schedule_calendar_transp(_ctx: Context, resource: Resource, value: Element | None) -> None:
  collection = _own_kind(resource, CollectionKind.CALENDAR)
  if collection is None or resource.binding is not None:
    raise DavError(403, 'not possible here', dav('cannot-modify-protected-property'))
  collection.transparent = value is not None and xml.child(value, cal('transparent')) is not None


@_live(cal('supported-calendar-component-set'))
async def _supported_calendar_component_set(_ctx: Context, resource: Resource) -> Element | None:
  collection = _own_kind(resource, CollectionKind.CALENDAR, CollectionKind.INBOX)
  if collection is None:
    return None
  names = collection.components or list(ical.MAIN_COMPONENTS)
  return element(cal('supported-calendar-component-set'), *(element(cal('comp'), name=name) for name in names))


@_live(cal('supported-calendar-data'))
async def _supported_calendar_data(_ctx: Context, resource: Resource) -> Element | None:
  if _own_kind(resource, CollectionKind.CALENDAR, CollectionKind.INBOX) is None:
    return None
  return element(cal('supported-calendar-data'), element(cal('calendar-data'), content_type='text/calendar', version='2.0'))


@_live(card('supported-address-data'))
async def _supported_address_data(_ctx: Context, resource: Resource) -> Element | None:
  if _own_kind(resource, CollectionKind.ADDRESSBOOK) is None:
    return None
  types = [element(card('address-data-type'), content_type='text/vcard', version=version) for version in vcard.VERSIONS]
  return element(card('supported-address-data'), *types)


def _constant(tag: str, value: Callable[[Context], str], *kinds: CollectionKind) -> None:
  async def get(ctx: Context, resource: Resource) -> Element | None:
    return element(tag, text=value(ctx)) if _own_kind(resource, *kinds) is not None else None

  LIVE[tag] = LiveProperty(get)


_CALENDARS = (CollectionKind.CALENDAR, CollectionKind.INBOX, CollectionKind.OUTBOX)
_constant(cal('max-resource-size'), lambda ctx: str(ctx.settings.dav.max_resource_kb * 1024), *_CALENDARS)
_constant(card('max-resource-size'), lambda ctx: str(ctx.settings.dav.max_resource_kb * 1024), CollectionKind.ADDRESSBOOK)
_constant(cal('min-date-time'), lambda _ctx: times.format_utc(ical.MIN_DATE), *_CALENDARS)
_constant(cal('max-date-time'), lambda _ctx: times.format_utc(ical.MAX_DATE), *_CALENDARS)
_constant(cal('max-instances'), lambda ctx: str(ctx.settings.dav.max_instances), *_CALENDARS)
_constant(cal('max-attendees-per-instance'), lambda ctx: str(ctx.settings.dav.max_attendees), *_CALENDARS)


def _collation_set(tag: str, member: str, *kinds: CollectionKind) -> None:
  async def get(_ctx: Context, resource: Resource) -> Element | None:
    if _own_kind(resource, *kinds) is None:
      return None
    return element(tag, *(element(member, text=name) for name in COLLATIONS))

  LIVE[tag] = LiveProperty(get)


_collation_set(cal('supported-collation-set'), cal('supported-collation'), *_CALENDARS)
_collation_set(card('supported-collation-set'), card('supported-collation'), CollectionKind.ADDRESSBOOK)


@_live(cal('schedule-tag'))
async def _schedule_tag(_ctx: Context, resource: Resource) -> Element | None:
  if resource.item is None or resource.item.schedule_tag is None:
    return None
  return element(cal('schedule-tag'), text=quoted(resource.item.schedule_tag))


# --- reading ------------------------------------------------------------------------------------------------------------


def _dead_scope(resource: Resource) -> sa.ColumnElement[bool] | None:
  if resource.item is not None:
    return DeadProperty.item_id == resource.item.id
  if resource.kind == ResourceKind.COLLECTION and resource.collection is not None:
    return DeadProperty.collection_id == resource.collection.id
  return None


async def _dead_properties(ctx: Context, resource: Resource) -> dict[str, DeadProperty]:
  scope = _dead_scope(resource)
  if scope is None or (await content.load(ctx, resource)).reduced:  # they may tell what a private entry is about
    return {}
  return {row.name: row for row in (await ctx.session.scalars(sa.select(DeadProperty).where(scope))).all()}


@dataclasses.dataclass(frozen=True, slots=True)
class PropRequest:
  """Which properties a client asked for.

  Attributes:
    names: Clark names (`DAV:prop`, or `DAV:include` of allprop).
    allprop: Every RFC 4918 and dead property.
    names_only: Only names (`DAV:propname`).
  """

  names: tuple[str, ...] = ()
  allprop: bool = False
  names_only: bool = False

  @classmethod
  def of(cls, node: Element | None) -> 'PropRequest':
    """Read a PROPFIND body or the same elements of a report.

    Args:
      node: The parent of `DAV:prop`, `DAV:allprop` or `DAV:propname`; None means allprop.

    Returns:
      The request.

    Raises:
      DavError: 400 if none of them is present, or for very many properties.
    """
    if node is None:
      return cls(allprop=True)
    if xml.child(node, dav('propname')) is not None:
      return cls(names_only=True)
    if xml.child(node, dav('allprop')) is not None:
      include = xml.child(node, dav('include'))
      return cls(tuple(xml.name_of(item) for item in include) if include is not None else (), allprop=True)
    prop = xml.child(node, dav('prop'))
    if prop is None:
      raise DavError(400, 'expected prop, allprop or propname')
    names = tuple(dict.fromkeys(xml.name_of(item) for item in prop))
    if len(names) > MAX_REQUESTED:  # every resource of the answer names them all
      raise DavError(400, f'at most {MAX_REQUESTED} properties can be requested')
    return cls(names)


async def read(ctx: Context, resource: Resource, request: PropRequest, extra: Iterable[Element] = ()) -> PropStat:
  """Collect the requested properties of a resource.

  Args:
    ctx: The request.
    resource: The resource.
    request: What was asked for.
    extra: Properties computed by a report (e.g. `CALDAV:calendar-data`).

  Returns:
    The properties by status.
  """
  computed = {xml.name_of(node): node for node in extra}
  dead = await _dead_properties(ctx, resource) if request.allprop or request.names_only or any(name not in LIVE for name in request.names) else {}
  names = list(request.names)
  if request.allprop:
    names = [*(name for name, prop in LIVE.items() if prop.in_allprop), *dead, *names]
  elif request.names_only:
    names = [*LIVE, *dead]
  implicit = {name for name, prop in LIVE.items() if prop.in_allprop} if request.allprop else set(LIVE) if request.names_only else set[str]()

  stats = PropStat()
  for name in dict.fromkeys(names):
    try:
      if name in computed:
        node: Element | None = computed[name]
      elif name in LIVE:
        node = await LIVE[name].get(ctx, resource)
      else:
        node = xml.parse_fragment(dead[name].value) if name in dead else None
    except DavError as exc:
      if name not in implicit:
        stats.failed.setdefault(exc.status if exc.status in xml.STATUS_LINES else 403, []).append(name)
      continue
    if node is not None:
      stats.found.append(element(name) if request.names_only else node)
    elif name not in implicit:
      stats.failed.setdefault(404, []).append(name)
  return stats


# --- writing ------------------------------------------------------------------------------------------------------------


def changes_of(root: Element) -> list[tuple[str, Element | None]]:
  """The instructions of a PROPPATCH, extended MKCOL or MKCALENDAR body, in document order.

  Args:
    root: The root element.

  Returns:
    Property names with their new element; None removes the property.
  """
  result: list[tuple[str, Element | None]] = []
  for instruction in root:
    prop = xml.child(instruction, dav('prop'))
    if prop is None or instruction.tag not in {dav('set'), dav('remove')}:
      continue
    result += [(xml.name_of(item), item if instruction.tag == dav('set') else None) for item in prop]
  return result


async def _change_dead(ctx: Context, resource: Resource, name: str, value: Element | None) -> None:
  scope = _dead_scope(resource)
  if scope is None:
    raise DavError(403, 'this resource does not store properties')
  if (await content.load(ctx, resource)).reduced:
    raise DavError(403, 'this entry is private')
  if resource.binding is not None and resource.item is None:
    # the right to change the own home is enough to get here; these properties belong to the collection of the owner
    await ctx.require(resource, Privilege.WRITE_PROPERTIES)
  row = await ctx.session.scalar(sa.select(DeadProperty).where(scope, DeadProperty.name == name))
  text = xml.to_text(value) if value is not None else ''
  if text:
    if len(name) > quotas.MAX_PROPERTY_NAME or len(text.encode()) > quotas.MAX_PROPERTY_BYTES:
      raise quotas.exceeded('the property is too long')
    if row is None and (await ctx.session.scalar(sa.select(sa.func.count()).select_from(DeadProperty).where(scope)) or 0) >= quotas.MAX_PROPERTIES:
      raise quotas.exceeded(f'at most {quotas.MAX_PROPERTIES} properties can be stored')
    owner_id = resource.need_collection().owner_id
    (await quotas.usage(ctx.session, owner_id, ctx.settings.dav)).add(size=len(text.encode()) - (len(row.value.encode()) if row is not None else 0))
  if value is None:
    if row is not None:
      await ctx.session.delete(row)
  elif row is not None:
    row.value = text
  else:
    owner = {'item_id': resource.item.id} if resource.item is not None else {'collection_id': resource.need_collection().id}
    ctx.session.add(DeadProperty(name=name, value=text, **owner))
  await ctx.session.flush()


async def _refuse(_ctx: Context, _resource: Resource, _value: Element | None) -> None:
  raise DavError(403, 'protected property', dav('cannot-modify-protected-property'))


async def write(ctx: Context, resource: Resource, changes: list[tuple[str, Element | None]]) -> PropStat:
  """Apply property changes: all or none (RFC 4918 §9.2); on failure the caller must roll back.

  Args:
    ctx: The request.
    resource: The resource.
    changes: Result of `changes_of`.

  Returns:
    Property names by status; `failed` is empty on success.
  """
  stats = PropStat()
  done: list[str] = []
  for name, value in changes:
    live = LIVE.get(name)
    try:
      if live is None:
        await _change_dead(ctx, resource, name, value)
      else:
        await (live.set or _refuse)(ctx, resource, value)
        await ctx.session.flush()
    except DavError as exc:
      status = exc.status if exc.status in xml.STATUS_LINES else 403
      stats.failed.setdefault(status, []).append(name)
      if exc.condition is not None:
        stats.conditions[status] = exc.condition
    else:
      done.append(name)
  if stats.failed:
    if done:
      stats.failed[424] = done
  else:
    stats.found = [element(name) for name in dict.fromkeys(done)]
  return stats
