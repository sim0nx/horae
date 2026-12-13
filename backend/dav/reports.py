"""REPORT: CalDAV (RFC 4791 §7), CardDAV (RFC 6352 §8), collection sync (RFC 6578) and principals (RFC 3744 §9)."""

import dataclasses
import datetime as dt
import itertools
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator

import fastapi
import sqlalchemy as sa
from sqlalchemy import orm
from sqlalchemy.ext.asyncio import AsyncSession

from backend.dav import content, properties, resources, urls, xml
from backend.dav.context import Context, document
from backend.dav.errors import DavError, calendar_condition, card_condition
from backend.dav.privileges import Privilege
from backend.dav.properties import PropRequest
from backend.dav.resources import Resource, ResourceKind
from backend.dav.xml import Element, cal, card, dav, element
from backend.db.base import utcnow
from backend.db.models import Collection, CollectionKind, DavPrincipal, Item, Tombstone
from backend.ical import calendar as ical
from backend.ical import contentlines, filters, freebusy, retrieval, times, vcard
from backend.ical.filters import CompFilter, MatchType, ParamFilter, PropFilter, TextMatch, TimeRange
from backend.ical.retrieval import CompSelection, DataRequest
from backend.services import compute, items
from backend.services import freebusy as freebusy_service
from backend.services.collections import check_timezone

Report = Callable[[Context, Resource, Element], Awaitable[fastapi.Response]]
CALENDAR_HOLDERS = frozenset({CollectionKind.CALENDAR, CollectionKind.INBOX})


# --- reading the request ------------------------------------------------------------------------------------------------


MAX_FILTER_ELEMENTS = 500
MAX_EXPANDED = 1000  # resources in one expand-property: groups and their members multiply with every level
MAX_ANSWER_BYTES = 100 * 1024 * 1024  # calendar or address data in one answer
_NAME = re.compile(r'[^\W\d][\w.-]*')


def _time_range(node: Element | None) -> TimeRange | None:
  if node is None:
    return None
  start, end = node.get('start'), node.get('end')
  try:
    window = TimeRange(times.parse_utc(start) if start is not None else ical.MIN_DATE, times.parse_utc(end) if end is not None else ical.MAX_DATE)
  except ValueError as exc:
    raise calendar_condition('valid-filter', str(exc)) from exc
  if (start is None and end is None) or window.start >= window.end:
    raise calendar_condition('valid-filter', 'a time-range needs a start before its end')
  return window


def _number(text: str) -> int | None:
  return int(text) if re.fullmatch(r'[0-9]{1,9}', text) else None


def _flag(node: Element, name: str) -> bool:
  return (node.get(name) or 'no').lower() == 'yes'


def _text_match(node: Element, error: Callable[[str, str], DavError]) -> TextMatch:
  collation = node.get('collation') or 'i;ascii-casemap'
  match_type = node.get('match-type') or MatchType.CONTAINS
  if collation not in {*filters.COLLATIONS, 'default'}:
    raise error('supported-collation', f'collation {collation} is not supported')
  if match_type not in set(MatchType):
    raise error('supported-filter', f'match-type {match_type} is not supported')
  return TextMatch(node.text or '', collation, (node.get('negate-condition') or 'no').lower() == 'yes', MatchType(match_type))


def _name(node: Element, error: Callable[[str, str], DavError]) -> str:
  name = node.get('name')
  if name is None or not name:
    raise error('valid-filter', f'{xml.name_of(node)} needs a name')
  return name.upper()


def _param_filter(node: Element, namespace: Callable[[str], str], error: Callable[[str, str], DavError]) -> ParamFilter:
  match = xml.child(node, namespace('text-match'))
  return ParamFilter(_name(node, error), xml.child(node, namespace('is-not-defined')) is not None, _text_match(match, error) if match is not None else None)


def _prop_filter(node: Element, namespace: Callable[[str], str], error: Callable[[str, str], DavError]) -> PropFilter:
  name = _name(node, error)
  group, dot, rest = name.rpartition('.')
  return PropFilter(
    rest,
    is_not_defined=xml.child(node, namespace('is-not-defined')) is not None,
    time_range=_time_range(xml.child(node, namespace('time-range'))),
    text_matches=tuple(_text_match(item, error) for item in xml.children(node, namespace('text-match'))),
    params=tuple(_param_filter(item, namespace, error) for item in xml.children(node, namespace('param-filter'))),
    any_of=namespace is card and (node.get('test') or 'anyof') == 'anyof',
    group=group if dot else None,
  )


def _comp_filter(node: Element) -> CompFilter:
  return CompFilter(
    _name(node, calendar_condition),
    is_not_defined=xml.child(node, cal('is-not-defined')) is not None,
    time_range=_time_range(xml.child(node, cal('time-range'))),
    props=tuple(_prop_filter(item, cal, calendar_condition) for item in xml.children(node, cal('prop-filter'))),
    children=tuple(_comp_filter(item) for item in xml.children(node, cal('comp-filter'))),
  )


def _check_size(node: Element | None, error: Callable[[str, str], DavError]) -> None:
  # every condition is tested against every object
  if node is not None and sum(1 for _ in node.iter()) > MAX_FILTER_ELEMENTS:
    raise error('valid-filter', 'the filter has too many conditions')


def calendar_filter(root: Element) -> CompFilter:
  """Read a `CALDAV:filter`.

  Args:
    root: The report element.

  Returns:
    The filter of the VCALENDAR component.

  Raises:
    DavError: 403 `valid-filter`.
  """
  node = xml.child(root, cal('filter'))
  _check_size(node, calendar_condition)
  comps = xml.children(node, cal('comp-filter')) if node is not None else []
  if len(comps) != 1 or (comps[0].get('name') or '').upper() != 'VCALENDAR':
    raise calendar_condition('valid-filter', 'the filter needs one comp-filter for VCALENDAR')
  return _comp_filter(comps[0])


def _selection(node: Element) -> CompSelection:
  return CompSelection(
    (node.get('name') or '').upper(),
    all_props=xml.child(node, cal('allprop')) is not None,
    props=tuple(((item.get('name') or '').upper(), _flag(item, 'novalue')) for item in xml.children(node, cal('prop'))),
    all_comps=xml.child(node, cal('allcomp')) is not None,
    comps=tuple(_selection(item) for item in xml.children(node, cal('comp'))),
  )


def _data_request(root: Element) -> DataRequest | None:
  prop = xml.child(root, dav('prop'))
  node = xml.child(prop, cal('calendar-data')) if prop is not None else None
  if node is None:
    return None
  if (node.get('content-type') or 'text/calendar') != 'text/calendar' or (node.get('version') or '2.0') != '2.0':
    raise calendar_condition('supported-calendar-data', 'only text/calendar 2.0 is supported')
  comp = xml.child(node, cal('comp'))
  return DataRequest(
    _selection(comp) if comp is not None else None,
    _time_range(xml.child(node, cal('expand'))),
    _time_range(xml.child(node, cal('limit-recurrence-set'))),
    _time_range(xml.child(node, cal('limit-freebusy-set'))),
  )


def _query_timezone(root: Element, fallback: str | None) -> dt.tzinfo:
  node = xml.child(root, cal('timezone'))
  if node is not None:
    return times.timezone_of(check_timezone(xml.text_of(node)))
  named = xml.child(root, cal('timezone-id'))  # RFC 7809
  if named is not None:
    found = times.timezone_by_id(xml.text_of(named))
    if found is None:
      raise calendar_condition('valid-timezone', f'unknown timezone {xml.text_of(named)}')
    return found
  return times.timezone_of(fallback)


# --- answering ----------------------------------------------------------------------------------------------------------


@dataclasses.dataclass(slots=True)
class _Answer:
  ctx: Context
  request: PropRequest
  nodes: list[Element] = dataclasses.field(default_factory=list)
  size: int = 0

  async def add(self, resource: Resource, extra: tuple[Element, ...] = ()) -> None:
    self.size += sum(len(node.text or '') for node in extra)
    stats = await properties.read(self.ctx, resource, self.request, extra)
    self.nodes.append(xml.response(resource.url, stats, minimal=self.ctx.prefers('return', 'minimal')))

  def is_full(self, limit: int) -> bool:
    return len(self.nodes) >= limit or self.size >= MAX_ANSWER_BYTES

  def truncated(self, url: str) -> None:
    # RFC 4791 §7.8, RFC 6352 §8.6.1, RFC 6578 §3.6
    self.nodes.append(xml.status_response(url, 507, dav('number-of-matches-within-limits')))

  def document(self, *extra: Element) -> fastapi.Response:
    return document(xml.multistatus(self.nodes, *extra))


async def _collections_for(ctx: Context, resource: Resource, kinds: frozenset[CollectionKind]) -> list[Resource]:
  # a query addresses a collection, one object (depth 0), or a home whose collections are searched (depth 1 or more)
  if resource.collection is not None:
    if resource.collection.kind not in kinds:
      raise DavError(403, 'this report is not supported here', dav('supported-report'))
    return [resource]
  if resource.kind != ResourceKind.HOME:
    raise DavError(403, 'this report is not supported here', dav('supported-report'))
  if ctx.depth(default='0') == '0':
    return []
  return [member for member in await resources.members(ctx.session, ctx.caller, resource) if member.collection is not None and member.collection.kind in kinds]


async def _candidates(ctx: Context, target: Resource, *conditions: sa.ColumnElement[bool]) -> AsyncIterator[list[Resource]]:
  if target.item is not None:
    yield [target]
  elif target.kind == ResourceKind.COLLECTION and target.collection is not None and ctx.depth(default='0') != '0':
    async for part in items.in_parts(ctx.session, Item.collection_id == target.collection.id, *conditions):
      yield [resources.object_in(target, row.name, row) for row in part]


async def _calendar_data(ctx: Context, resource: Resource, request: DataRequest, timezone: dt.tzinfo) -> Element:
  loaded = await content.load(ctx, resource)
  text = loaded.text
  if not request.is_plain:
    try:
      tree = loaded.tree or ical.parse_tree(text)
      text = await compute.run(retrieval.apply, tree, request, timezone=timezone, limit=ctx.settings.dav.max_instances)
    except ical.TooManyInstancesError as exc:
      raise calendar_condition('max-instances', str(exc)) from exc
  return element(cal('calendar-data'), text=text.replace('\r\n', '\n'))


async def _matching(ctx: Context, candidates: AsyncIterator[list[Resource]], node: CompFilter, timezone: dt.tzinfo) -> AsyncIterator[Resource]:
  # in parts, because most of the time goes into changing threads if every object is tested on its own
  def test(part: list[content.Content]) -> list[bool]:
    return [filters.matches_calendar(node, item.tree or ical.parse_tree(item.text), timezone) for item in part]

  async for part in candidates:
    try:
      matches = await compute.run(test, [await content.load(ctx, candidate) for candidate in part])
    except ical.TooManyInstancesError as exc:
      raise calendar_condition('max-instances', str(exc)) from exc
    for candidate, found in zip(part, matches, strict=True):
      if found:
        yield candidate


async def calendar_query(ctx: Context, resource: Resource, root: Element) -> fastapi.Response:
  """`CALDAV:calendar-query` (RFC 4791 §7.8).

  Args:
    ctx: The request.
    resource: A calendar, a calendar home or an object.
    root: The report element.

  Returns:
    The matching objects.
  """
  node = calendar_filter(root)
  data = _data_request(root)
  answer = _Answer(ctx, PropRequest.of(root if len(root) and any(child.tag != cal('filter') for child in root) else None))
  windows = filters.time_ranges(node)
  limit = ctx.settings.dav.max_results
  for target in await _collections_for(ctx, resource, CALENDAR_HOLDERS):
    await ctx.require(target, Privilege.READ_CONTENT)
    timezone = _query_timezone(root, target.need_collection().timezone)
    conditions = [freebusy_service.in_range(window.start, window.end) for window in windows]
    async for candidate in _matching(ctx, _candidates(ctx, target, *conditions), node, timezone):
      if answer.is_full(limit):
        answer.truncated(resource.url)
        return answer.document()
      await answer.add(candidate, (await _calendar_data(ctx, candidate, data, timezone),) if data is not None else ())
  return answer.document()


async def _multiget(
  ctx: Context, resource: Resource, root: Element, kinds: frozenset[CollectionKind], data: Callable[[Resource], Awaitable[tuple[Element, ...]]]
) -> fastapi.Response:
  links = list(dict.fromkeys(xml.text_of(node) for node in xml.children(root, dav('href'))))
  if not links:
    raise DavError(400, 'the report needs at least one href')
  if len(links) > ctx.settings.dav.max_multiget:
    raise DavError(403, f'at most {ctx.settings.dav.max_multiget} hrefs are allowed', dav('number-of-matches-within-limits'))
  answer = _Answer(ctx, PropRequest.of(root))
  parents: dict[str, Resource | None] = {}
  for link in links:
    try:
      path = resources.path_of(link)
    except DavError:
      answer.nodes.append(xml.status_response(link, 404))
      continue
    folder, _, name = path.rpartition('/')
    if folder not in parents:
      try:
        parent = await ctx.resolve(f'{folder}/')
      except DavError:
        parents[folder] = None
      else:
        parents[folder] = parent if parent.collection is not None and parent.collection.kind in kinds else None
    parent = parents[folder]
    inside = parent is not None and (parent.url == resource.url or parent.url.startswith(resource.url) or resource.url == parent.url + name)
    if parent is None or parent.collection is None or not inside:
      answer.nodes.append(xml.status_response(link, 404))
      continue
    if not await ctx.privileges(parent) & Privilege.READ_CONTENT:
      answer.nodes.append(xml.status_response(link, 403))
      continue
    segments = resources.decode_path(path)
    item = await ctx.session.scalar(sa.select(Item).where(Item.collection_id == parent.collection.id, Item.name == segments[-1]))
    if item is None:
      answer.nodes.append(xml.status_response(link, 404))
      continue
    if answer.is_full(len(links) + 1):
      answer.nodes.append(xml.status_response(link, 507))
      continue
    member = resources.object_in(parent, item.name, item)
    await answer.add(member, await data(member))
  return answer.document()


async def calendar_multiget(ctx: Context, resource: Resource, root: Element) -> fastapi.Response:
  """`CALDAV:calendar-multiget` (RFC 4791 §7.9).

  Args:
    ctx: The request.
    resource: The calendar.
    root: The report element.

  Returns:
    The requested objects.
  """
  request = _data_request(root)
  timezone = times.timezone_of(resource.collection.timezone if resource.collection is not None else None)

  async def data(member: Resource) -> tuple[Element, ...]:
    return (await _calendar_data(ctx, member, request, timezone),) if request is not None else ()

  return await _multiget(ctx, resource, root, CALENDAR_HOLDERS, data)


async def free_busy_query(ctx: Context, resource: Resource, root: Element) -> fastapi.Response:
  """`CALDAV:free-busy-query` (RFC 4791 §7.10): needs only `CALDAV:read-free-busy`.

  Args:
    ctx: The request.
    resource: A calendar or a calendar home.
    root: The report element.

  Returns:
    An iCalendar VFREEBUSY.
  """
  window = _time_range(xml.child(root, cal('time-range')))
  if window is None:
    raise DavError(400, 'the report needs a time-range')
  calendars: list[Collection] = []
  for target in await _collections_for(ctx, resource, frozenset({CollectionKind.CALENDAR})):
    if not await ctx.privileges(target) & Privilege.READ_FREE_BUSY:
      if resource.kind == ResourceKind.COLLECTION:
        raise DavError(404, 'not found')  # RFC 4791 §7.10: do not reveal the calendar
      continue
    calendars.append(target.need_collection())
  try:
    periods = await freebusy_service.busy_in(ctx.session, calendars, window.start, window.end, limit=ctx.settings.dav.max_instances)
  except ical.TooManyInstancesError as exc:
    raise calendar_condition('max-instances', str(exc)) from exc
  text = freebusy.to_vcalendar(periods, window.start, window.end, now=utcnow())
  return fastapi.Response(text, media_type='text/calendar; charset=utf-8')


# --- CardDAV ------------------------------------------------------------------------------------------------------------


def _address_request(root: Element) -> Callable[[str], Element] | None:
  prop = xml.child(root, dav('prop'))
  node = xml.child(prop, card('address-data')) if prop is not None else None
  if node is None:
    return None
  version = node.get('version')
  if (node.get('content-type') or 'text/vcard') != 'text/vcard' or (version is not None and version not in vcard.VERSIONS):
    raise card_condition('supported-address-data', 'only text/vcard 3.0 and 4.0 are supported')
  selected = xml.children(node, card('prop'))
  names = frozenset(((item.get('name') or '').upper(), _flag(item, 'novalue')) for item in selected) if selected else None

  def build(text: str) -> Element:
    if names is not None or (version is not None and vcard.version_of(text) != version):
      parsed = vcard.parse_card(text)
      text = contentlines.serialize(vcard.select(vcard.convert(parsed, version) if version is not None else parsed, names))
    return element(card('address-data'), text=text.replace('\r\n', '\n'))

  return build


async def addressbook_query(ctx: Context, resource: Resource, root: Element) -> fastapi.Response:
  """`CARDDAV:addressbook-query` (RFC 6352 §8.6).

  Args:
    ctx: The request.
    resource: An address book, an address book home or an object.
    root: The report element.

  Returns:
    The matching cards.
  """
  node = xml.child(root, card('filter'))
  if node is None:
    raise card_condition('valid-filter', 'the report needs a filter')
  _check_size(node, card_condition)
  wanted = [_prop_filter(item, card, card_condition) for item in xml.children(node, card('prop-filter'))]
  any_of = (node.get('test') or 'anyof') == 'anyof'
  limit = ctx.settings.dav.max_results
  count = xml.child(limits, card('nresults')) if (limits := xml.child(root, card('limit'))) is not None else None
  if count is not None and (number := _number(xml.text_of(count))) is not None:
    limit = min(limit, number)
  build = _address_request(root)
  answer = _Answer(ctx, PropRequest.of(root))

  def test(texts: list[str]) -> list[bool]:
    return [filters.matches_card(wanted, vcard.parse_card(text), any_of=any_of) for text in texts]

  for target in await _collections_for(ctx, resource, frozenset({CollectionKind.ADDRESSBOOK})):
    await ctx.require(target, Privilege.READ_CONTENT)
    async for part in _candidates(ctx, target):
      texts = [(await content.load(ctx, candidate)).text for candidate in part]
      for candidate, text, found in zip(part, texts, await compute.run(test, texts), strict=True):
        if not found:
          continue
        if answer.is_full(limit):
          answer.truncated(resource.url)
          return answer.document()
        await answer.add(candidate, (build(text),) if build is not None else ())
  return answer.document()


async def addressbook_multiget(ctx: Context, resource: Resource, root: Element) -> fastapi.Response:
  """`CARDDAV:addressbook-multiget` (RFC 6352 §8.7).

  Args:
    ctx: The request.
    resource: The address book.
    root: The report element.

  Returns:
    The requested cards.
  """
  build = _address_request(root)

  async def data(member: Resource) -> tuple[Element, ...]:
    return (build((await content.load(ctx, member)).text),) if build is not None else ()

  return await _multiget(ctx, resource, root, frozenset({CollectionKind.ADDRESSBOOK}), data)


# --- RFC 6578 -----------------------------------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True, slots=True)
class _Change:
  # an object (id and size), or a removed one; a name is either, never both (storing removes the tombstone)
  seq: int
  name: str
  item: tuple[uuid.UUID, int] | None = None
  removed: bool = False


def _bytewise(session: AsyncSession, column: orm.QueryableAttribute[str]) -> sa.ColumnElement[str]:
  # names compare by their bytes, as Python compares the strings: PostgreSQL's "C" collation, SQLite's default
  return column.collate('C') if session.get_bind().dialect.name == 'postgresql' else column.expression


def _after(session: AsyncSession, seq: orm.QueryableAttribute[int], name: orm.QueryableAttribute[str], position: items.SyncPosition) -> sa.ColumnElement[bool]:
  # the changes after a position, in the order of (change number, name)
  if position.name is None:
    return seq > position.seq
  return sa.or_(seq > position.seq, sa.and_(seq == position.seq, _bytewise(session, name) > position.name))


async def sync_collection(ctx: Context, resource: Resource, root: Element) -> fastapi.Response:
  """`DAV:sync-collection` (RFC 6578 §3.2).

  Args:
    ctx: The request.
    resource: The collection.
    root: The report element.

  Returns:
    What changed since the token, and the new token.
  """
  collection = resource.collection
  if resource.kind != ResourceKind.COLLECTION or collection is None or collection.kind == CollectionKind.OUTBOX:
    raise DavError(403, 'this report is not supported here', dav('supported-report'))
  await ctx.require(resource, Privilege.READ_CONTENT)
  if ctx.header('depth') not in {None, '0'}:
    raise DavError(400, 'the report needs Depth: 0')
  level = xml.text_of(xml.child(root, dav('sync-level'))) or ctx.depth(default='1')
  if level not in {'1', 'infinite', 'infinity'}:
    raise DavError(400, 'invalid sync-level')
  token = xml.text_of(xml.child(root, dav('sync-token')))
  since = items.parse_sync_token(collection, token) if token else items.SyncPosition(0)

  limit = ctx.settings.dav.max_results
  node = xml.child(root, dav('limit'))
  wanted = xml.text_of(xml.child(node, dav('nresults'))) if node is not None else ''
  if (number := _number(wanted)) is not None and number > 0:
    limit = min(limit, number)

  # in the order of (change number, name), so that a truncated answer can stop inside one change (RFC 6578 §3.6)
  session = ctx.session
  changed = (
    sa.select(Item.id, Item.size, Item.seq, Item.name)
    .where(Item.collection_id == collection.id, _after(session, Item.seq, Item.name, since))
    .order_by(Item.seq, _bytewise(session, Item.name))
    .limit(limit + 1)
  )
  rows: list[_Change] = [_Change(row.seq, row.name, item=(row.id, row.size)) for row in (await session.execute(changed)).all()]
  if token:  # an initial sync has nothing to remove; later ones also name what came and went in between (RFC 6578 §3.5.2)
    removed = (
      sa.select(Tombstone.seq, Tombstone.name)
      .where(Tombstone.collection_id == collection.id, _after(session, Tombstone.seq, Tombstone.name, since))
      .order_by(Tombstone.seq, _bytewise(session, Tombstone.name))
      .limit(limit + 1)
    )
    rows += [_Change(row.seq, row.name, removed=True) for row in (await session.execute(removed)).all()]
  rows.sort(key=lambda row: (row.seq, row.name))

  answer = _Answer(ctx, PropRequest.of(root))
  for row in rows[:limit]:
    if row.removed:
      answer.nodes.append(xml.status_response(resource.url + urls.quote(row.name), 404))
  async for part in items.by_id(session, [row.item for row in rows[:limit] if row.item is not None]):
    for item in part:
      await answer.add(resources.object_in(resource, item.name, item))
  if len(rows) > limit:
    last = rows[limit - 1]
    reached = items.SyncPosition(last.seq, last.name)
    answer.truncated(resource.url)
  else:
    reached = items.SyncPosition(collection.sync_seq)
  return answer.document(element(dav('sync-token'), text=items.sync_token_at(collection, reached)))


# --- principals ---------------------------------------------------------------------------------------------------------

SEARCHABLE = {dav('displayname'): DavPrincipal.display_name, cal('calendar-user-address-set'): DavPrincipal.email}


async def principal_property_search(ctx: Context, resource: Resource, root: Element) -> fastapi.Response:
  """`DAV:principal-property-search` (RFC 3744 §9.4).

  Args:
    ctx: The request.
    resource: Any resource; the search always covers all principals.
    root: The report element.

  Returns:
    The matching principals.
  """
  ctx.own_principal_id()
  applies_to_all = xml.child(root, dav('apply-to-principal-collection-set')) is not None
  if not applies_to_all and resource.kind not in {ResourceKind.PRINCIPALS, ResourceKind.ROOT}:
    raise DavError(403, 'search the principal collection', dav('supported-report'))
  _check_size(root, lambda _name, message: DavError(403, message, dav('number-of-matches-within-limits')))
  conditions: list[sa.ColumnElement[bool]] = []
  for search in xml.children(root, dav('property-search')):
    prop = xml.child(search, dav('prop'))
    match = xml.child(search, dav('match'))
    text = xml.text_of(match).lower()
    names = [xml.name_of(item) for item in prop] if prop is not None else []
    mode = (match.get('match-type') if match is not None else None) or 'contains'
    for name in names:
      if name == cal('calendar-user-type'):
        kinds = [kind for kind, cutype in properties.CUTYPES.items() if text in cutype.lower()]
        conditions.append(DavPrincipal.kind.in_(kinds))
      elif name in SEARCHABLE:
        column = sa.func.lower(SEARCHABLE[name])
        needle = text.removeprefix('mailto:')
        test = {'starts-with': column.startswith, 'ends-with': column.endswith}.get(mode, column.contains)
        conditions.append(column == needle if mode == 'equals' else test(needle, autoescape=True))
      else:
        conditions.append(sa.false())
  if not conditions:
    raise DavError(400, 'the report needs a property-search')
  combined = sa.or_(*conditions) if root.get('test') == 'anyof' else sa.and_(*conditions)
  limit = ctx.settings.dav.max_results
  rows = (await ctx.session.scalars(sa.select(DavPrincipal).where(combined).order_by(DavPrincipal.display_name).limit(limit + 1))).all()
  answer = _Answer(ctx, PropRequest.of(root if xml.child(root, dav('prop')) is not None else None))
  for row in rows[:limit]:
    await answer.add(Resource(ResourceKind.PRINCIPAL, urls.principal_url(row), principal=row, name=row.name))
  if len(rows) > limit:
    answer.truncated(resource.url)
  return answer.document()


async def principal_search_property_set(_ctx: Context, _resource: Resource, _root: Element) -> fastapi.Response:
  """`DAV:principal-search-property-set` (RFC 3744 §9.5).

  Args:
    _ctx: The request.
    _resource: Any resource.
    _root: The report element.

  Returns:
    The searchable properties.
  """
  entries = []
  for name, text in ((dav('displayname'), 'Name'), (cal('calendar-user-address-set'), 'E-mail address'), (cal('calendar-user-type'), 'Type')):
    description = element(dav('description'), text=text)
    description.set('{http://www.w3.org/XML/1998/namespace}lang', 'en')
    entries.append(element(dav('principal-search-property'), element(dav('prop'), element(name)), description))
  return document(element(dav('principal-search-property-set'), *entries), 200)


async def principal_match(ctx: Context, resource: Resource, root: Element) -> fastapi.Response:
  """`DAV:principal-match` (RFC 3744 §9.3).

  Args:
    ctx: The request.
    resource: Where to search.
    root: The report element.

  Returns:
    The caller's principals, or resources whose given property names the caller.
  """
  ctx.own_principal_id()
  answer = _Answer(ctx, PropRequest.of(root if xml.child(root, dav('prop')) is not None else None))
  wanted = xml.child(root, dav('principal-property'))
  own = {urls.principal_url(row) for row in (await ctx.session.scalars(sa.select(DavPrincipal).where(DavPrincipal.id.in_(ctx.caller.identities)))).all()}
  async for part in resources.member_parts(ctx.session, ctx.caller, resource):
    for member in part:
      if wanted is None:
        matches = member.kind == ResourceKind.PRINCIPAL and member.url in own
      else:
        stats = await properties.read(ctx, member, PropRequest(tuple(xml.name_of(item) for item in wanted)))
        matches = any(xml.text_of(link) in own for prop in stats.found for link in xml.children(prop, dav('href')))
      if matches:
        await answer.add(member)
  return answer.document()


async def acl_principal_prop_set(ctx: Context, resource: Resource, root: Element) -> fastapi.Response:
  """`DAV:acl-principal-prop-set` (RFC 3744 §9.2).

  Args:
    ctx: The request.
    resource: The resource whose ACL names the principals.
    root: The report element.

  Returns:
    Properties of the principals in the ACL.
  """
  await ctx.require(resource, Privilege.READ_ACL)
  stats = await properties.read(ctx, resource, PropRequest((dav('acl'), dav('owner'))))
  links = dict.fromkeys(xml.text_of(node) for prop in stats.found for node in prop.iter(dav('href')) if xml.text_of(node).startswith(urls.PRINCIPALS))
  answer = _Answer(ctx, PropRequest.of(root))
  for link in links:
    await answer.add(await ctx.resolve(link))
  return answer.document()


async def expand_property(ctx: Context, resource: Resource, root: Element) -> fastapi.Response:
  """`DAV:expand-property` (RFC 3253 §3.8).

  Args:
    ctx: The request.
    resource: The resource.
    root: The report element.

  Returns:
    The properties, with the resources they link to expanded in place.
  """
  return document(xml.multistatus([await _expanded(ctx, resource, root, 0, itertools.count(1))]))


async def _expanded(ctx: Context, resource: Resource, node: Element, depth: int, counter: Iterator[int]) -> Element:
  if depth > 5:
    raise DavError(403, 'the report is nested too deeply')
  if next(counter) > MAX_EXPANDED:
    raise DavError(403, 'the report covers too many resources', dav('number-of-matches-within-limits'))
  if any(_NAME.fullmatch(item.get('name') or '') is None or set('{}') & set(item.get('namespace') or '') for item in xml.children(node, dav('property'))):
    raise DavError(400, 'invalid property name')
  wanted = {f'{{{item.get("namespace") or "DAV:"}}}{item.get("name")}': item for item in xml.children(node, dav('property'))}
  stats = await properties.read(ctx, resource, PropRequest(tuple(wanted)))
  for prop in stats.found:
    nested = wanted.get(xml.name_of(prop))
    if nested is None or not xml.children(nested, dav('property')):
      continue
    for link in xml.children(prop, dav('href')):
      try:
        target = await ctx.resolve(resources.path_of(xml.text_of(link)))
      except DavError:
        continue
      if await ctx.privileges(target) & Privilege.READ_CONTENT:
        prop.replace(link, await _expanded(ctx, target, nested, depth + 1, counter))
  return xml.response(resource.url, stats, minimal=ctx.prefers('return', 'minimal'))


REPORTS: dict[str, Report] = {
  cal('calendar-query'): calendar_query,
  cal('calendar-multiget'): calendar_multiget,
  cal('free-busy-query'): free_busy_query,
  card('addressbook-query'): addressbook_query,
  card('addressbook-multiget'): addressbook_multiget,
  dav('sync-collection'): sync_collection,
  dav('principal-property-search'): principal_property_search,
  dav('principal-search-property-set'): principal_search_property_set,
  dav('principal-match'): principal_match,
  dav('acl-principal-prop-set'): acl_principal_prop_set,
  dav('expand-property'): expand_property,
}


async def report(ctx: Context) -> fastapi.Response:
  """REPORT (RFC 3253 §3.6).

  Args:
    ctx: The request.

  Returns:
    The report.

  Raises:
    DavError: 403 `DAV:supported-report` for an unknown report.
  """
  root = ctx.xml()
  handler = REPORTS.get(xml.name_of(root))
  if handler is None:
    raise DavError(403, f'report {xml.name_of(root)} is not supported', dav('supported-report'))
  resource = await ctx.resolve()
  if resource.kind == ResourceKind.UNMAPPED or (resource.kind == ResourceKind.ITEM and resource.item is None):
    raise DavError(404, 'not found')
  if handler is not free_busy_query and resource.kind not in {ResourceKind.ROOT, ResourceKind.PRINCIPALS, ResourceKind.PRINCIPAL}:
    await ctx.require(resource, Privilege.READ_CONTENT)
  return await handler(ctx, resource, root)
