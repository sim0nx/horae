"""Whole calendars and address books as files: merging objects for an export, splitting a file for an import."""

import dataclasses
import logging
import uuid
from collections.abc import AsyncIterator, Iterable

from backend.dav.errors import DavError
from backend.db.engine import Database
from backend.db.models import Collection, CollectionKind, Item
from backend.ical import calendar as ical
from backend.ical import contentlines, retrieval, times, vcard
from backend.ical.contentlines import Component, ContentLineError, Prop
from backend.ical.freebusy import PRODID
from backend.services import compute, items

logger = logging.getLogger(__name__)

MAX_OBJECTS = 50_000
MAX_EXPANDED_BYTES = 256 * 1024 * 1024


@dataclasses.dataclass(frozen=True, slots=True)
class Part:
  """One object of an imported file.

  Attributes:
    uid: Its UID.
    data: The object.
  """

  uid: str
  data: str


async def nothing() -> AsyncIterator[str]:
  """The body of an answer to HEAD.

  Yields:
    Nothing.
  """
  for text in ():
    yield text


async def export(database: Database, collection: Collection, *, details: bool) -> AsyncIterator[str]:
  """A collection as one file, written while it is sent; the caller has checked the access.

  Args:
    database: The database: the session of the request ends before the file is sent.
    collection: The collection.
    details: The reader sees the details of private entries.

  Yields:
    Parts of an iCalendar stream with every timezone once, or of a vCard file.
  """
  mine = Item.collection_id == collection.id
  async with database.session() as session:
    if collection.kind == CollectionKind.ADDRESSBOOK:
      async for part in items.in_parts(session, mine):
        yield ''.join(item.data if item.data.endswith('\n') else f'{item.data}\r\n' for item in part)
      return
    header = [Prop('VERSION', '2.0'), Prop('PRODID', PRODID), Prop('X-WR-CALNAME', contentlines.escape(collection.display_name))]
    if collection.color is not None:
      header.append(Prop('X-APPLE-CALENDAR-COLOR', collection.color))
    start, end, _ = contentlines.serialize(Component('VCALENDAR', header)).partition('END:VCALENDAR')
    yield start
    known: set[str] = set()
    for timezones in (True, False):  # programs expect the timezones before the entries that use them
      async for part in items.in_parts(session, mine):
        yield await compute.run(_exported, [item.data for item in part], known, timezones=timezones, details=details)
    yield f'{end}\r\n'


def _exported(texts: list[str], known: set[str], *, timezones: bool, details: bool) -> str:
  # the timezones that were not written yet, or the entries
  found: list[Component] = []
  for text in texts:
    try:
      tree = ical.parse_tree(text)
    except ical.InvalidCalendarError:
      logger.exception('cannot export a stored object')
      continue
    if not timezones and not details and retrieval.is_private(tree):
      tree = retrieval.hide_details(tree)
    for component in tree.children:
      if (component.name == 'VTIMEZONE') != timezones:
        continue
      if timezones:
        if component.value('TZID') in known:
          continue
        known.add(component.value('TZID'))
      found.append(component)
  return ''.join(contentlines.serialize(component) for component in found)


def _used_timezones(components: Iterable[Component]) -> list[str]:
  found: dict[str, None] = {}
  for component in components:
    for prop in component.props:
      for tzid in prop.params.get('TZID', ()):
        found[tzid] = None
    found.update(dict.fromkeys(_used_timezones(component.children)))
  return list(found)


def _timezone(tzid: str, known: dict[str, Component]) -> Component:
  if tzid in known:
    return known[tzid]
  # exports of other programs often leave out VTIMEZONE; add the one of the IANA database
  if times.timezone_by_id(tzid) is None:
    raise DavError(422, f'the file uses the timezone {tzid} without defining it')
  return contentlines.parse(times.vtimezone(tzid))[0].children[0]


def split_calendar(text: str) -> list[Part]:
  """Split an iCalendar file into one object per UID (RFC 4791 §4.1).

  Args:
    text: The file; it may hold several VCALENDARs.

  Returns:
    The objects; missing UID and DTSTAMP are added.

  Raises:
    DavError: 422 if it is not iCalendar.
  """
  try:
    roots = contentlines.parse(text)
  except ContentLineError as exc:
    raise DavError(422, str(exc)) from exc
  if not roots or any(root.name != 'VCALENDAR' for root in roots):
    raise DavError(422, 'not an iCalendar file')
  parts: list[Part] = []
  size = 0
  for root in roots:
    timezones = {item.value('TZID'): item for item in root.children if item.name == 'VTIMEZONE'}
    groups: dict[str, list[Component]] = {}
    for component in root.children:
      if component.name not in ical.MAIN_COMPONENTS:
        continue
      if not component.value('UID').strip():
        component.set('UID', str(uuid.uuid4()))
      if component.get('DTSTAMP') is None:
        component.set('DTSTAMP', '19700101T000000Z')
      groups.setdefault(component.value('UID').strip(), []).append(component)
    header = [Prop('VERSION', '2.0'), Prop('PRODID', root.value('PRODID') or PRODID)]
    for tzid in _used_timezones(component for components in groups.values() for component in components):
      timezones[tzid] = _timezone(tzid, timezones)
    for uid, components in groups.items():
      children = [*(timezones[tzid] for tzid in _used_timezones(components)), *components]
      data = contentlines.serialize(Component('VCALENDAR', list(header), children))
      size += len(data)
      if size > MAX_EXPANDED_BYTES:
        raise DavError(422, 'the file is too large: every entry gets a copy of the timezones it uses')
      parts.append(Part(uid, data))
  return _limited(parts)


def split_cards(text: str) -> list[Part]:
  """Split a vCard file into cards.

  Args:
    text: The file.

  Returns:
    The cards; a missing UID is added.

  Raises:
    DavError: 422 if it is not vCard 3.0 or 4.0.
  """
  try:
    cards = contentlines.parse(text)
  except ContentLineError as exc:
    raise DavError(422, f'{exc} (vCard 2.1 is not supported)') from exc
  if not cards or any(item.name != 'VCARD' for item in cards):
    raise DavError(422, 'not a vCard file')
  parts = []
  for item in cards:
    if item.value('VERSION').strip() not in vcard.VERSIONS:
      raise DavError(422, f'vCard {item.value("VERSION")} is not supported')
    if not item.value('UID').strip():
      item.props.append(Prop('UID', f'urn:uuid:{uuid.uuid4()}'))
    parts.append(Part(item.value('UID').strip(), contentlines.serialize(item)))
  return _limited(parts)


def _limited(parts: list[Part]) -> list[Part]:
  if len(parts) > MAX_OBJECTS:
    raise DavError(422, f'the file has more than {MAX_OBJECTS} entries')
  return parts


def split(kind: CollectionKind, text: str) -> list[Part]:
  """Split an uploaded file for a collection.

  Args:
    kind: Kind of the collection it is imported into.
    text: The file.

  Returns:
    The objects.
  """
  return split_cards(text) if kind == CollectionKind.ADDRESSBOOK else split_calendar(text)
