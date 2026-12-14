"""WebDAV methods on resources: reading, storing, deleting, moving and creating collections.

Locks, grants and bindings are in `backend.dav.control`, reports in `backend.dav.reports`.
"""

import dataclasses
import datetime as dt
import email.utils
import logging
import urllib.parse
import uuid
from collections.abc import AsyncIterator

import fastapi
import fastapi.responses

from backend.api import state as app_state
from backend.dav import content, properties, resources, scheduling_post, xml
from backend.dav.context import Context, document, quoted, streamed_document
from backend.dav.errors import DavError, calendar_condition, card_condition
from backend.dav.privileges import Privilege
from backend.dav.properties import PropRequest
from backend.dav.resources import Resource, ResourceKind
from backend.dav.xml import Element, cal, card, dav, element
from backend.db.base import utcnow
from backend.db.models import Collection, CollectionKind, Item
from backend.ical import calendar as ical
from backend.ical import freebusy, times
from backend.services import access, audit, collections, compute, groups, items, quotas, scheduling, transfer
from backend.services import freebusy as freebusy_service

logger = logging.getLogger(__name__)

DAV_CLASSES = '1, 2, 3, access-control, extended-mkcol, bind, calendar-access, calendar-schedule, calendar-auto-schedule, calendar-availability, addressbook'
CALENDAR_TYPES = frozenset({'text/calendar', 'application/octet-stream', ''})
CARD_TYPES = frozenset({'text/vcard', 'text/x-vcard', 'text/directory', 'application/octet-stream', ''})
FREE_BUSY_PAST = dt.timedelta(days=7)
FREE_BUSY_FUTURE = dt.timedelta(days=92)

_READ = ('OPTIONS', 'GET', 'HEAD', 'PROPFIND', 'REPORT')


def allowed_methods(segments: list[str]) -> tuple[str, ...]:
  """The methods of a URL, judged by its form only (so OPTIONS reveals nothing about what exists).

  Args:
    segments: The decoded path below `/dav/`.

  Returns:
    The methods.
  """
  match segments:
    case ['principals', _]:
      return (*_READ, 'PROPPATCH', 'ACL')
    case ['calendars' | 'addressbooks', _]:
      return (*_READ, 'PROPPATCH', 'ACL', 'BIND', 'UNBIND', 'REBIND')
    case ['calendars', _, 'outbox']:
      return (*_READ, 'POST', 'PROPPATCH', 'ACL')
    case [('calendars' | 'addressbooks') as area, _, _]:
      create = ('MKCALENDAR', 'MKCOL') if area == 'calendars' else ('MKCOL',)
      return (*_READ, 'POST', 'DELETE', 'MOVE', 'PROPPATCH', *create, 'ACL', 'LOCK', 'UNLOCK')
    case ['calendars' | 'addressbooks', _, _, _]:
      return (*_READ, 'PUT', 'DELETE', 'COPY', 'MOVE', 'PROPPATCH', 'LOCK', 'UNLOCK')
    case _:
      return _READ


async def options(ctx: Context) -> fastapi.Response:
  """OPTIONS: what the server can do at a URL.

  Args:
    ctx: The request.

  Returns:
    The response with DAV and Allow headers.
  """
  headers = {'DAV': DAV_CLASSES, 'Allow': ', '.join(allowed_methods(resources.decode_path(ctx.raw_path))), 'MS-Author-Via': 'DAV'}
  return fastapi.Response(status_code=200, headers=headers)


# --- GET ----------------------------------------------------------------------------------------------------------------


def _not_modified(ctx: Context, changed: dt.datetime) -> bool:
  since = ctx.header('if-modified-since')
  if since is None or ctx.header('if-none-match') is not None:
    return False
  try:
    limit = email.utils.parsedate_to_datetime(since)
  except ValueError:
    return False
  return limit.tzinfo is not None and changed.replace(microsecond=0) <= limit


def _entity_headers(item: Item, etag: str) -> dict[str, str]:
  headers = {'ETag': quoted(etag), 'Last-Modified': properties.http_date(item.updated_at), 'Cache-Control': 'private, no-cache'}
  if item.schedule_tag is not None:
    headers['Schedule-Tag'] = quoted(item.schedule_tag)
  return headers


async def get(ctx: Context) -> fastapi.Response:
  """GET and HEAD: an object, or a whole collection as one file.

  Args:
    ctx: The request.

  Returns:
    The content.
  """
  resource = resources.existing(await ctx.resolve())
  if resource.item is None:
    return await collection_file(ctx, resource)
  await ctx.require(resource, Privilege.READ_CONTENT)
  await ctx.check_conditions(resource)
  loaded = await content.load(ctx, resource)
  headers = _entity_headers(resource.item, loaded.etag)
  if _not_modified(ctx, resource.item.updated_at):
    return fastapi.Response(status_code=304, headers=headers)
  return fastapi.Response(loaded.text, media_type=content.media_type(resource), headers=headers)


async def collection_file(ctx: Context, resource: Resource) -> fastapi.Response:
  """A calendar as iCalendar stream, an address book as vCard file, or only the busy times if the caller may not see more.

  Args:
    ctx: The request.
    resource: The collection.

  Returns:
    The file.
  """
  collection = resource.collection
  if resource.kind != ResourceKind.COLLECTION or collection is None or collection.kind in collections.SCHEDULING_KINDS:
    await ctx.require(resource, Privilege.READ_CONTENT)
    return fastapi.Response('This is a CalDAV and CardDAV server; open it with a calendar or contacts application.\n', media_type='text/plain')
  mask = await ctx.privileges(resource)
  if collection.kind == CollectionKind.CALENDAR and mask & Privilege.READ == Privilege.READ_FREE_BUSY:
    return await busy_file(ctx, [collection])
  await ctx.require(resource, Privilege.READ_CONTENT)
  headers = {'Cache-Control': 'private, no-cache', 'Last-Modified': properties.http_date(collection.updated_at)}
  kind, suffix = ('text/vcard', 'vcf') if collection.kind == CollectionKind.ADDRESSBOOK else ('text/calendar', 'ics')
  details = access.sees_details(ctx.caller, collection, mask)
  # what this caller sees depends on private events
  etag = quoted(items.etag_of(f'{items.sync_token(collection)} {details} {collection.display_name} {collection.color}'))
  headers['ETag'] = etag
  if etag in (ctx.header('if-none-match') or ''):
    return fastapi.Response(status_code=304, headers=headers)
  headers['Content-Disposition'] = f"attachment; filename*=UTF-8''{urllib.parse.quote(collection.name)}.{suffix}"
  body = transfer.export(app_state.database(ctx.request), collection, details=details) if ctx.request.method != 'HEAD' else transfer.nothing()
  return fastapi.responses.StreamingResponse(body, media_type=f'{kind}; charset=utf-8', headers=headers)


async def busy_file(ctx: Context, calendars: list[Collection]) -> fastapi.Response:
  """The busy times of calendars for the next months, or the window given in `start` and `end`.

  Args:
    ctx: The request.
    calendars: The calendars.

  Returns:
    A VFREEBUSY.

  Raises:
    DavError: 400 for an invalid window.
  """
  now = utcnow()
  query = ctx.request.query_params
  try:
    start = times.parse_utc(query['start']) if 'start' in query else now - FREE_BUSY_PAST
    end = times.parse_utc(query['end']) if 'end' in query else max(start, now) + FREE_BUSY_FUTURE
  except (ValueError, OverflowError) as exc:
    raise DavError(400, str(exc)) from exc
  if not start < end <= start + dt.timedelta(days=3 * 366):
    raise DavError(400, 'invalid time window')
  periods = await freebusy_service.busy_in(ctx.session, calendars, start, end, limit=ctx.settings.dav.max_instances)
  text = freebusy.to_vcalendar(periods, start, end, now=now)
  return fastapi.Response(text, media_type='text/calendar; charset=utf-8', headers={'Cache-Control': 'private, no-cache'})


# --- PUT and POST -------------------------------------------------------------------------------------------------------


def _decoded(ctx: Context, collection: Collection) -> str:
  is_card = collection.kind == CollectionKind.ADDRESSBOOK
  condition = card_condition if is_card else calendar_condition
  media_type = (ctx.header('content-type') or '').partition(';')[0].strip().lower()
  if media_type not in (CARD_TYPES if is_card else CALENDAR_TYPES):
    raise condition('supported-address-data' if is_card else 'supported-calendar-data', f'{media_type} is not supported here')
  try:
    return ctx.body.decode('utf-8')
  except UnicodeDecodeError as exc:
    raise condition('valid-address-data' if is_card else 'valid-calendar-data', 'the data is not UTF-8') from exc


async def _store(ctx: Context, parent: Resource, name: str) -> fastapi.Response:
  collection = parent.need_collection()
  if collection.kind in collections.SCHEDULING_KINDS:
    raise DavError(403, 'scheduling collections are filled by the server')
  sent = _decoded(ctx, collection)
  data = await compute.run(ical.with_timezones, sent) if collection.kind == CollectionKind.CALENDAR else sent
  mask = await ctx.privileges(parent)
  seq = await items.lock_collection(ctx.session, collection)
  target = resources.object_in(parent, name, await items.find(ctx.session, collection, name))
  await ctx.require(target, Privilege.WRITE_CONTENT if target.item is not None else Privilege.BIND)
  await ctx.check_conditions(target)
  await ctx.check_locks(target, membership=target.item is None)
  created = target.item is None
  if not created and (await content.load(ctx, target)).reduced:
    raise DavError(403, 'this entry is private: its details are hidden and would be lost')
  saved = await scheduling.save(ctx.session, collection, name, data, seq=seq, settings=ctx.settings.dav, existing=target.item, mask=mask, url=parent.url)
  if ctx.actor is not None:
    await audit.count_activity(ctx.session, actor=ctx.actor, collection=collection, operation=ctx.request.method)
  target = resources.object_in(parent, name, saved.item)
  headers = {'Last-Modified': properties.http_date(saved.item.updated_at)}
  if saved.item.schedule_tag is not None:
    headers['Schedule-Tag'] = quoted(saved.item.schedule_tag)
  if created:
    headers['Location'] = target.url
  if ctx.prefers('return', 'representation'):  # RFC 8144
    loaded = await content.load(ctx, target)
    headers |= {'ETag': quoted(loaded.etag), 'Content-Location': target.url, 'Preference-Applied': 'return=representation'}
    return fastapi.Response(loaded.text, 201 if created else 200, headers, media_type=content.media_type(target))
  if saved.unchanged and data == sent:
    headers['ETag'] = quoted(saved.item.etag)  # only if stored as sent (RFC 4791 §5.3.4)
  return fastapi.Response(status_code=201 if created else 204, headers=headers)


async def put(ctx: Context) -> fastapi.Response:
  """PUT: create or replace an object.

  Args:
    ctx: The request.

  Returns:
    201 or 204.

  Raises:
    DavError: With the violated precondition.
  """
  if ctx.header('content-range') is not None:
    raise DavError(400, 'partial updates are not supported')
  resource = await ctx.resolve_target()
  if resource.kind != ResourceKind.ITEM:
    raise DavError(409 if resource.kind == ResourceKind.UNMAPPED else 405, 'objects are stored inside calendars and address books')
  parent = dataclasses.replace(resource, kind=ResourceKind.COLLECTION, url=resource.url.rpartition('/')[0] + '/', item=None, name='')
  return await _store(ctx, parent, resource.name)


async def post(ctx: Context) -> fastapi.Response:
  """POST: add a member with a name chosen by the server (RFC 5995), or ask for free/busy time (RFC 6638 §5).

  Args:
    ctx: The request.

  Returns:
    The response.

  Raises:
    DavError: 405 for other resources.
  """
  resource = resources.existing(await ctx.resolve())
  collection = resource.collection
  if resource.kind != ResourceKind.COLLECTION or collection is None:
    raise DavError(405, 'POST is not possible here')
  if collection.kind == CollectionKind.OUTBOX:
    return await scheduling_post.free_busy(ctx, resource)
  suffix = 'vcf' if collection.kind == CollectionKind.ADDRESSBOOK else 'ics'
  return await _store(ctx, resource, f'{uuid.uuid4()}.{suffix}')


# --- DELETE -------------------------------------------------------------------------------------------------------------


async def delete_item(ctx: Context, resource: Resource) -> None:
  """Delete an object, sending the cancellation or refusal it implies.

  Args:
    ctx: The request.
    resource: The object.
  """
  collection = resource.need_collection()
  mask = await ctx.require(resource, Privilege.UNBIND)
  seq = await items.lock_collection(ctx.session, collection)
  current = resources.existing(dataclasses.replace(resource, item=await items.find(ctx.session, collection, resource.name)))
  await ctx.check_conditions(current)
  await ctx.check_locks(current, membership=True)
  if current.item is not None:
    silent = (ctx.header('schedule-reply') or 'T').upper() == 'F'
    await scheduling.removed(ctx.session, collection, current.item, settings=ctx.settings.dav, mask=mask, send_reply=not silent)
    await items.delete(ctx.session, collection, current.item, seq=seq)
    if ctx.actor is not None:
      await audit.count_activity(ctx.session, actor=ctx.actor, collection=collection, operation='DELETE')


async def delete_collection(ctx: Context, resource: Resource) -> None:
  """Delete a collection, or remove a binding from a home (the bound collection stays).

  Args:
    ctx: The request.
    resource: The collection.

  Raises:
    DavError: 403 if that is not possible.
  """
  if resource.principal is None:
    raise DavError(403, 'this collection cannot be deleted')
  await ctx.require(resources.home_of(resource.principal, resource.home or CollectionKind.CALENDAR), Privilege.UNBIND)
  if resource.binding is not None:
    await ctx.session.delete(resource.binding)
    await ctx.session.flush()
    return
  collection = resource.need_collection()
  await ctx.check_conditions(resource)
  if collection.kind not in collections.SCHEDULING_KINDS:
    await items.lock_collection(ctx.session, collection)
    await ctx.check_locks(resource)
  await scheduling.delete_collection(ctx.session, collection, settings=ctx.settings.dav)


async def delete(ctx: Context) -> fastapi.Response:
  """DELETE.

  Args:
    ctx: The request.

  Returns:
    204.

  Raises:
    DavError: 403 for resources that cannot be deleted.
  """
  resource = resources.existing(await ctx.resolve())
  if resource.kind == ResourceKind.ITEM:
    await delete_item(ctx, resource)
  elif resource.kind == ResourceKind.COLLECTION:
    if ctx.depth(default='infinity') != 'infinity':
      raise DavError(400, 'collections are deleted with Depth: infinity')
    await delete_collection(ctx, resource)
    ctx.audit('dav.delete', resource, {'binding': resource.binding is not None})
  else:
    raise DavError(403, 'this resource cannot be deleted')
  return fastapi.Response(status_code=204)


# --- PROPFIND and PROPPATCH ---------------------------------------------------------------------------------------------


async def propfind(ctx: Context) -> fastapi.Response:
  """PROPFIND (RFC 4918 §9.1).

  Args:
    ctx: The request.

  Returns:
    The properties of the resource and, at depth 1, of its members.

  Raises:
    DavError: 403 `DAV:propfind-finite-depth` for depth infinity.
  """
  depth = ctx.depth(default='infinity')
  request = PropRequest.of(ctx.xml(dav('propfind')) if ctx.body.strip() else None)
  resource = resources.existing(await ctx.resolve())
  mask = await ctx.privileges(resource)
  if not mask & Privilege.READ_CONTENT and resource.kind not in {ResourceKind.ROOT, ResourceKind.HOMES, ResourceKind.PRINCIPALS}:
    if not mask & Privilege.READ_FREE_BUSY:
      raise ctx.denied(resource, Privilege.READ_CONTENT)
    depth = '0'  # free/busy access reveals the calendar itself, but not what is in it
  if depth == 'infinity':
    raise DavError(403, 'use Depth: 0 or 1', dav('propfind-finite-depth'))
  minimal = ctx.prefers('return', 'minimal')
  without_root = ctx.prefers('depth-noroot') and depth == '1'  # RFC 8144 §4

  async def described(member: Resource) -> Element:
    return xml.response(member.url, await properties.read(ctx, member, request), minimal=minimal)

  first = [] if without_root else [await described(resource)]  # before the answer starts: its errors are still errors
  headers = {'Preference-Applied': 'return=minimal'} if minimal else None
  if depth != '1':
    return document(xml.multistatus(first), headers=headers)

  async def parts() -> AsyncIterator[list[Element]]:
    # the members are described while the answer is sent, part by part: a collection may hold more objects than fit
    # into memory as one XML tree
    yield first
    try:
      async for part in resources.member_parts(ctx.session, ctx.caller, resource):
        yield [await described(member) for member in part]
    except Exception:
      # the status line is sent already: end with a well-formed document that says the answer is incomplete
      logger.exception('PROPFIND of %s failed while its answer was sent', resource.url)
      yield [xml.status_response(resource.url, 500)]

  return streamed_document(parts(), headers)


async def proppatch(ctx: Context) -> fastapi.Response:
  """PROPPATCH (RFC 4918 §9.2): all changes or none.

  Args:
    ctx: The request.

  Returns:
    The result per property; the dispatcher rolls back if one failed.
  """
  changes = properties.changes_of(ctx.xml(dav('propertyupdate')))
  resource = resources.existing(await ctx.resolve())
  scope = resource
  if resource.binding is not None and resource.kind == ResourceKind.COLLECTION and resource.principal is not None:
    # name and colour of a bound collection are the caller's own (see the setters); the rest needs access to the collection
    scope = resources.home_of(resource.principal, resource.home or CollectionKind.CALENDAR)
  await ctx.require(scope, Privilege.WRITE_PROPERTIES)
  await ctx.check_conditions(resource)
  await ctx.check_locks(resource)
  stats = await properties.write(ctx, resource, changes)
  if stats.failed:
    await ctx.session.rollback()
  else:
    ctx.audit('dav.proppatch', resource, {'properties': len(changes)})
    if resource.kind == ResourceKind.COLLECTION and resource.collection is not None and resource.binding is None:
      resource.collection.updated_at = utcnow()
  if ctx.prefers('return', 'minimal') and not stats.failed:
    return fastapi.Response(status_code=200, headers={'Preference-Applied': 'return=minimal'})  # RFC 8144 §2.1
  return document(xml.multistatus([xml.response(resource.url, stats)]))


# --- MKCOL and MKCALENDAR -----------------------------------------------------------------------------------------------


def _requested_kind(ctx: Context, values: dict[str, Element | None], home: CollectionKind) -> CollectionKind:
  if ctx.request.method == 'MKCALENDAR':
    if home != CollectionKind.CALENDAR:
      raise calendar_condition('calendar-collection-location-ok', 'calendars are created in the calendar home')
    return CollectionKind.CALENDAR
  resource_type = values.get(dav('resourcetype'))
  kinds = {xml.name_of(node) for node in resource_type} if resource_type is not None else set[str]()
  wanted = {CollectionKind.CALENDAR: {dav('collection'), cal('calendar')}, CollectionKind.ADDRESSBOOK: {dav('collection'), card('addressbook')}}
  if kinds != wanted[home]:
    raise DavError(403, f'only {home.value}s can be created here (extended MKCOL with a resourcetype)', dav('valid-resourcetype'))
  return home


async def mkcol(ctx: Context) -> fastapi.Response:
  """MKCALENDAR (RFC 4791 §5.3.1) and extended MKCOL (RFC 5689).

  Args:
    ctx: The request.

  Returns:
    201, or the properties that could not be set.

  Raises:
    DavError: 405 if the URL is in use, 403 for unsupported types or places.
  """
  resource = await ctx.resolve()
  if resource.kind in {ResourceKind.COLLECTION, ResourceKind.ITEM} and (resource.item is not None or resource.kind == ResourceKind.COLLECTION):
    raise DavError(405, 'this URL is in use', dav('resource-must-be-null'))
  if resource.kind == ResourceKind.ITEM:
    raise calendar_condition('calendar-collection-location-ok', 'calendars and address books cannot be nested')
  if resource.kind != ResourceKind.UNMAPPED or resource.principal is None or resource.home is None:
    raise DavError(403, 'collections are created in a calendar or address book home')
  home = resources.home_of(resource.principal, resource.home)
  await ctx.require(home, Privilege.BIND)

  is_calendar = ctx.request.method == 'MKCALENDAR'
  changes: list[tuple[str, Element | None]] = []
  if ctx.body.strip():
    if not is_calendar and 'xml' not in (ctx.header('content-type') or 'xml'):
      raise DavError(415, 'the body of MKCOL is XML')
    changes = properties.changes_of(ctx.xml(cal('mkcalendar') if is_calendar else dav('mkcol')))
  values = dict(changes)
  kind = _requested_kind(ctx, values, resource.home)
  component_set = values.get(cal('supported-calendar-component-set'))
  components = [(node.get('name') or '').upper() for node in xml.children(component_set, cal('comp'))] if component_set is not None else []
  name = xml.text_of(values.get(dav('displayname')))
  await quotas.check_collections(ctx.session, resource.principal, ctx.settings.dav)
  collection = await collections.create(ctx.session, resource.principal, kind, name=resource.name, display_name=name, components=components)

  # these are fixed at creation and have no setter
  handled = {dav('resourcetype'), cal('supported-calendar-component-set')}
  created = dataclasses.replace(resource, kind=ResourceKind.COLLECTION, collection=collection)
  stats = await properties.write(ctx, created, [(tag, value) for tag, value in changes if tag not in handled])
  headers = {'Cache-Control': 'no-cache', 'Location': resource.url}
  if not stats.failed:
    await groups.show_to_members(ctx.session, collection, ctx.settings.dav)
    ctx.audit('dav.mkcalendar' if is_calendar else 'dav.mkcol', created)
    return fastapi.Response(status_code=201, headers=headers)
  # RFC 5689 §3: nothing is created; the status of the response is that of the first real failure
  propstats = [node for node in xml.response(resource.url, stats) if node.tag == dav('propstat')]
  root = element(cal('mkcalendar-response') if is_calendar else dav('mkcol-response'), *propstats)
  return document(root, next(code for code in stats.failed if code != 424))


# --- COPY and MOVE ------------------------------------------------------------------------------------------------------


def _destination(ctx: Context) -> str:
  value = ctx.header('destination')
  if value is None:
    raise DavError(400, 'the Destination header is missing')
  try:
    parts = urllib.parse.urlsplit(value)
  except ValueError as exc:
    raise DavError(400, 'invalid Destination') from exc
  if parts.netloc and parts.netloc.lower() != (ctx.header('host') or '').lower():
    raise DavError(502, 'the destination is on another server')
  return parts.path


def _overwrites(ctx: Context) -> bool:
  return (ctx.header('overwrite') or 'T').upper() != 'F'


async def _move_collection(ctx: Context, resource: Resource, target: Resource) -> fastapi.Response:
  # a rename inside one home; the other moves would change the owner and thereby all access rights
  if resource.principal is None or target.principal is None or resource.home is None or resource.principal.id != target.principal.id:
    raise DavError(403, 'collections can only be renamed within their home')
  if resource.home != target.home or (resource.collection is not None and resource.collection.kind in collections.SCHEDULING_KINDS):
    raise DavError(403, 'this collection cannot be moved there')
  if target.kind != ResourceKind.UNMAPPED:
    raise DavError(403 if _overwrites(ctx) else 412, 'the destination exists')
  await ctx.require(resources.home_of(resource.principal, resource.home), Privilege.BIND | Privilege.UNBIND)
  await ctx.check_conditions(resource)
  await ctx.check_locks(resource)
  name = collections.check_name(target.name)
  if await collections.name_taken(ctx.session, resource.principal, resource.home, name):
    raise DavError(403, 'this name is reserved')
  if resource.binding is not None:
    resource.binding.name = name
  else:
    resource.need_collection().name = name
  await ctx.session.flush()
  ctx.audit(f'dav.{ctx.request.method.lower()}', resource, {'to': target.url})
  return fastapi.Response(status_code=201, headers={'Location': target.url})


async def move_to(ctx: Context, resource: Resource, destination: str) -> fastapi.Response:
  """Move or copy a resource.

  Args:
    ctx: The request; its method decides between moving and copying.
    resource: The source.
    destination: Percent-encoded path.

  Returns:
    201, or 204 if something was replaced.

  Raises:
    DavError: 403, 409 or 412 if that is not possible.
  """
  is_move = ctx.request.method != 'COPY'
  target = await ctx.resolve_target(destination)
  if resource.url.rstrip('/') == target.url.rstrip('/'):
    raise DavError(403, 'source and destination are the same')
  if resource.kind == ResourceKind.COLLECTION and is_move:
    return await _move_collection(ctx, resource, target)
  if resource.kind != ResourceKind.ITEM or target.kind != ResourceKind.ITEM:
    raise DavError(403, 'only objects can be copied, into a calendar or address book')
  source, dest = resource.need_collection(), target.need_collection()
  if dest.kind in collections.SCHEDULING_KINDS or source.kind in collections.SCHEDULING_KINDS or source.kind != dest.kind:
    raise DavError(403, 'the destination does not store such objects')
  source_mask = await ctx.require(resource, Privilege.READ_CONTENT | (Privilege.UNBIND if is_move else Privilege.NONE))

  # always in the same order, so that two opposite moves cannot block each other
  seqs = {row.id: await items.lock_collection(ctx.session, row) for row in sorted({source.id: source, dest.id: dest}.values(), key=lambda row: row.id)}
  resource = resources.existing(dataclasses.replace(resource, item=await items.find(ctx.session, source, resource.name)))
  target = dataclasses.replace(target, item=await items.find(ctx.session, dest, target.name))
  item, replaced = resource.item, target.item
  if item is None:
    raise DavError(404, 'not found')
  dest_mask = await ctx.require(target, Privilege.WRITE_CONTENT if replaced is not None else Privilege.BIND)
  await ctx.check_conditions(resource)
  if is_move:
    await ctx.check_locks(resource, membership=True)
  await ctx.check_locks(target, membership=replaced is None)
  if replaced is not None and not _overwrites(ctx):
    raise DavError(412, 'the destination exists')
  if (await content.load(ctx, resource)).reduced:
    raise DavError(403, 'this entry is private: its details are hidden and would be lost')

  if replaced is not None:
    await scheduling.removed(ctx.session, dest, replaced, settings=ctx.settings.dav, mask=dest_mask)
    await items.delete(ctx.session, dest, replaced, seq=seqs[dest.id])
  if is_move and source.owner_id == dest.owner_id:
    await items.move(ctx.session, source, dest, item, target.name, seqs=seqs, url=_folder(target.url))
    headers = {'ETag': quoted(item.etag)}
  else:
    if is_move:
      await scheduling.removed(ctx.session, source, item, settings=ctx.settings.dav, mask=source_mask)
    saved = await scheduling.save(
      ctx.session, dest, target.name, item.data, seq=seqs[dest.id], settings=ctx.settings.dav, existing=None, mask=dest_mask, url=_folder(target.url)
    )
    await items.copy_properties(ctx.session, item, saved.item, await quotas.usage(ctx.session, dest.owner_id, ctx.settings.dav))
    if is_move:
      await items.delete(ctx.session, source, item, seq=seqs[source.id])
    headers = {'ETag': quoted(saved.item.etag)}
  if replaced is None:
    headers['Location'] = target.url
  if ctx.actor is not None:
    operation = 'MOVE' if is_move else 'COPY'
    await audit.count_activity(ctx.session, actor=ctx.actor, collection=dest, operation=operation)
    if is_move:
      await audit.count_activity(ctx.session, actor=ctx.actor, collection=source, operation=operation)
  return fastapi.Response(status_code=201 if replaced is None else 204, headers=headers)


def _folder(url: str) -> str:
  return url.rpartition('/')[0] + '/'


async def copy_or_move(ctx: Context) -> fastapi.Response:
  """COPY and MOVE (RFC 4918 §9.8, §9.9).

  Args:
    ctx: The request.

  Returns:
    201 or 204.
  """
  return await move_to(ctx, resources.existing(await ctx.resolve()), _destination(ctx))
