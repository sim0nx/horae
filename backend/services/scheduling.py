"""Implicit scheduling between local principals (RFC 6638).

Storing an event sends the invitations, answers and cancellations it implies. Messages are put into the recipient's
inbox and applied to the recipient's calendar in the same transaction. For attendees without an account here the
organizer sees `SCHEDULE-STATUS=5.3` (no scheduling support).
"""

import dataclasses
import datetime as dt
import uuid

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.dav import urls
from backend.dav.errors import DavError, calendar_condition, need_privileges
from backend.dav.privileges import Privilege
from backend.dav.xml import cal, href
from backend.db.base import utcnow
from backend.db.models import BookingPolicy, Collection, CollectionKind, DavPrincipal, Item, OutsideHours
from backend.ical import calendar as ical
from backend.ical import contentlines, itip, times
from backend.ical.contentlines import Component
from backend.ical.itip import Role
from backend.services import access, collections, compute, freebusy, items, notifications, principals, quotas
from backend.services.rooms import ROOM_KINDS
from backend.settings import DavSettings

# RFC 5546 §3.6 / RFC 6638 §3.2.9
DELIVERED = '1.2'
NO_AUTHORITY = '3.8'
NO_SUPPORT = '5.3'
NOT_DELIVERED = '5.1'
BOOKING_HORIZON = dt.timedelta(days=366)


@dataclasses.dataclass(frozen=True, slots=True)
class Saved:
  """Result of storing an object.

  Attributes:
    item: The stored object.
    unchanged: It is stored exactly as sent (only then a PUT response may carry its ETag).
  """

  item: Item
  unchanged: bool


def new_tag() -> str:
  """A new `CALDAV:schedule-tag`.

  Returns:
    The tag without quotes.
  """
  return uuid.uuid4().hex


def _address(principal: DavPrincipal) -> str | None:
  return f'mailto:{principal.email}' if principal.email is not None else None


def _organizer_of(principal: DavPrincipal) -> str:
  # the normalised address a scheduling message of this principal carries as its organizer, '' without an e-mail
  address = _address(principal)
  return itip.normalize_address(address) if address is not None else ''


async def _objects_of(session: AsyncSession, owner: DavPrincipal, uid: str) -> list[tuple[Item, Collection]]:
  query = (
    sa.select(Item, Collection)
    .join(Collection, Collection.id == Item.collection_id)
    .where(Collection.owner_id == owner.id, Collection.kind == CollectionKind.CALENDAR, Item.uid == uid)
  )
  return [(row[0], row[1]) for row in (await session.execute(query)).all()]


async def _ensure_unique(session: AsyncSession, collection: Collection, uid: str, existing: Item | None) -> None:
  for other, other_collection in await _objects_of(session, collection.owner, uid):
    if other.schedule_tag is not None and (existing is None or other.id != existing.id):
      location = href(urls.collection_url(other_collection) + urls.quote(other.name))
      raise DavError(403, 'this meeting is already in another calendar', cal('unique-scheduling-object-resource'), content=(location,))


async def save(
  session: AsyncSession,
  collection: Collection,
  name: str,
  data: str,
  *,
  seq: int,
  settings: DavSettings,
  existing: Item | None,
  mask: Privilege = Privilege.ALL,
  url: str = '',
) -> Saved:
  """Store an object sent by a client and do the scheduling it implies.

  Args:
    session: The database session.
    collection: The collection (locked by the caller).
    name: URL segment.
    data: The object.
    seq: Change number from `items.lock_collection`.
    settings: DAV settings.
    existing: The object being replaced.
    mask: The caller's privileges on the collection.
    url: URL of the collection, for error messages.

  Returns:
    The stored object.

  Raises:
    DavError: With the violated precondition.
  """
  address = _address(collection.owner)
  tree: Component | None = None
  if settings.auto_schedule and collection.kind == CollectionKind.CALENDAR and address is not None:
    try:
      tree = (await compute.run(ical.validate, data, max_attendees=settings.max_attendees)).tree
    except ical.InvalidCalendarError as exc:
      raise calendar_condition(exc.precondition, str(exc)) from exc
  old = ical.parse_tree(existing.data) if existing is not None and tree is not None else None
  role, old_role = (itip.role_of(tree, address), itip.role_of(old, address)) if address is not None else (Role.NONE, Role.NONE)
  if tree is None or address is None or Role.NONE == role == old_role:
    # the usage is read again right before storing: the checks above take time, and other collections of the owner
    # may have filled up meanwhile (the lock covers this collection alone)
    item = await items.store(
      session, collection, name, data, seq=seq, settings=settings, existing=existing, url=url, usage=await quotas.usage(session, collection.owner_id, settings)
    )
    item.schedule_tag = None
    return Saved(item, unchanged=True)

  if len(itip.organizers(tree)) > 1:
    raise calendar_condition('same-organizer-in-all-components', 'all components must have the same organizer')
  needed = Privilege.SEND_REPLY if role == Role.ATTENDEE else Privilege.SEND_INVITE
  if not mask & needed:
    raise need_privileges(url, cal('schedule-send-reply' if role == Role.ATTENDEE else 'schedule-send-invite'))
  if role != Role.NONE:
    await _ensure_unique(session, collection, ical.master_of(tree).value('UID'), existing)

  before = contentlines.serialize(tree)
  if role == Role.ATTENDEE:
    await _answer(session, collection.owner, address, tree, old if old_role == Role.ATTENDEE else None, settings=settings)
  else:
    await _invite(session, collection.owner, address, tree, old if old_role == Role.ORGANIZER else None, settings=settings)
  after = contentlines.serialize(tree)
  unchanged = after == before
  item = await items.store(
    session,
    collection,
    name,
    data if unchanged else after,
    seq=seq,
    settings=settings,
    existing=existing,
    url=url,
    usage=await quotas.usage(session, collection.owner_id, settings),
  )
  item.schedule_tag = new_tag() if role != Role.NONE else None
  await session.flush()
  return Saved(item, unchanged)


async def removed(
  session: AsyncSession, collection: Collection, item: Item, *, settings: DavSettings, mask: Privilege = Privilege.ALL, send_reply: bool = True
) -> None:
  """Tell the others before an object is deleted: attendees get a cancellation, the organizer a refusal.

  Args:
    session: The database session.
    collection: Its collection.
    item: The object.
    settings: DAV settings.
    mask: The caller's privileges on the collection.
    send_reply: False if the client asked for silence (`Schedule-Reply: F`).

  Raises:
    DavError: 403 without the privilege to send.
  """
  address = _address(collection.owner)
  if not settings.auto_schedule or collection.kind != CollectionKind.CALENDAR or address is None or item.component == 'VCARD':
    return
  tree = ical.parse_tree(item.data)
  role = itip.role_of(tree, address)
  if role == Role.ORGANIZER:
    if not mask & Privilege.SEND_INVITE:
      raise need_privileges(urls.collection_url(collection), cal('schedule-send-invite'))
    for recipient in itip.attendees(tree):
      await _deliver_cancel(session, collection.owner, recipient, tree, settings)
  elif role == Role.ATTENDEE and send_reply:
    if not mask & Privilege.SEND_REPLY:
      raise need_privileges(urls.collection_url(collection), cal('schedule-send-reply'))
    cancelled = ical.master_of(tree).value('STATUS').upper() == 'CANCELLED'
    declined = {key: 'DECLINED' for key, status in itip.answers(tree, address).items() if status != 'DECLINED'}
    if declined and not cancelled:
      await _deliver_reply(session, collection.owner, address, tree, declined, settings=settings)


async def delete_collection(session: AsyncSession, collection: Collection, *, settings: DavSettings) -> None:
  """Delete a calendar or address book; its meetings are cancelled or declined first, as if deleted one by one.

  Args:
    session: The database session.
    collection: The collection.
    settings: DAV settings.
  """
  if not collections.receives_invitations(collection):  # else `collections.delete` refuses
    async for part in items.in_parts(session, Item.collection_id == collection.id, Item.schedule_tag.is_not(None)):
      for item in part:
        await removed(session, collection, item, settings=settings)
  await collections.delete(session, collection)


# --- organizer --------------------------------------------------------------------------------------------------------


async def _invite(session: AsyncSession, owner: DavPrincipal, address: str, tree: Component, old: Component | None, *, settings: DavSettings) -> None:
  itip.reset_answers(tree, old)
  recipients = itip.attendees(tree)
  for recipient in recipients:
    props = [prop for item in ical.main_components(tree) if (prop := itip.attendee(item, recipient)) is not None]
    forced = any((prop.params.pop('SCHEDULE-FORCE-SEND', None) or [''])[0].upper() == 'REQUEST' for prop in props)
    view = itip.view_for(tree, recipient)
    previous = itip.view_for(old, recipient) if old is not None else None
    if view is None or (not forced and itip.fingerprint(view) == itip.fingerprint(previous)):
      _keep_status(props, old, recipient)
      continue
    status, answer = await _deliver_request(session, owner, recipient, view, settings)
    for prop in props:
      prop.params['SCHEDULE-STATUS'] = [status]
      if answer is not None:
        prop.params['PARTSTAT'] = [answer]
  if old is not None:
    for recipient in itip.attendees(old):
      if recipient not in recipients and recipient != address:
        await _deliver_cancel(session, owner, recipient, old, settings)


def _keep_status(props: list[contentlines.Prop], old: Component | None, recipient: str) -> None:
  # clients usually drop SCHEDULE-STATUS; without a new message the last delivery status still holds
  if old is None:
    return
  known = next((prop.params.get('SCHEDULE-STATUS') for item in ical.main_components(old) if (prop := itip.attendee(item, recipient)) is not None), None)
  for prop in props:
    if known is not None:
      prop.params.setdefault('SCHEDULE-STATUS', known)


async def _inbox(session: AsyncSession, sender: DavPrincipal, recipient: DavPrincipal, privilege: Privilege) -> tuple[Collection | None, str]:
  inbox = await collections.scheduling_collection(session, recipient, CollectionKind.INBOX)
  if inbox is None:
    return None, NO_SUPPORT
  caller = await access.caller_for(session, sender)
  if not await access.privileges_on(session, caller, inbox) & privilege:
    return None, NO_AUTHORITY
  return inbox, DELIVERED


async def _deliver_request(session: AsyncSession, sender: DavPrincipal, recipient: str, view: Component, settings: DavSettings) -> tuple[str, str | None]:
  principal = await principals.by_address(session, recipient)
  if principal is None:
    return NO_SUPPORT, None
  inbox, status = await _inbox(session, sender, principal, Privilege.DELIVER_INVITE)
  if inbox is None:
    return status, None
  if ical.is_costly(view):
    return NOT_DELIVERED, None
  event = ical.master_of(view)
  uid, summary = event.value('UID'), event.value('SUMMARY')
  known = any(item.schedule_tag is not None for item, _calendar in await _objects_of(session, principal, uid))
  flooding = await quotas.is_flooding(session, sender, principal, settings)
  if not known and (flooding or not (await quotas.usage(session, principal.id, settings)).fits(objects=1, size=len(contentlines.serialize(view)))):
    return NOT_DELIVERED, None
  answer = await _automatic_answer(session, principal, view, uid)
  if answer is not None:
    for item in ical.main_components(view):
      if (prop := itip.attendee(item, recipient)) is not None:
        prop.params['PARTSTAT'] = [answer]
  if not flooding:
    await items.store_message(session, inbox, contentlines.serialize(itip.message(view, 'REQUEST', utcnow())), uid, summary, sender=sender, settings=settings)
  stored = await _apply(session, sender, principal, uid, view, settings=settings)
  if stored is not None and answer is None and principal.kind in ROOM_KINDS:
    await notifications.room_request(session, principal, stored)  # nobody answered for the room: its managers must
  return status, answer


async def _apply(session: AsyncSession, sender: DavPrincipal, principal: DavPrincipal, uid: str, view: Component, *, settings: DavSettings) -> Item | None:
  copies = [(item, calendar) for item, calendar in await _objects_of(session, principal, uid) if item.schedule_tag is not None]
  existing, calendar = copies[0] if copies else (None, await collections.default_calendar(session, principal))
  if calendar is None or (existing is None and event_type(view) not in calendar.components):
    return None
  if existing is not None and itip.organizers(ical.parse_tree(existing.data)) != {_organizer_of(sender)}:
    return None  # somebody else's meeting with this UID: the invitation stays in the inbox, as a cancellation checks
  seq = await items.lock_collection(session, calendar)
  if existing is None and await session.scalar(sa.select(Item.id).where(Item.collection_id == calendar.id, Item.uid == uid)) is not None:
    return None  # an unrelated object with this UID: never overwrite it, the message stays in the inbox
  merged = itip.merge_request(view, ical.parse_tree(existing.data) if existing is not None else None)
  name = existing.name if existing is not None else f'{uuid.uuid4()}.ics'
  item = await items.store(session, calendar, name, contentlines.serialize(merged), seq=seq, settings=settings, existing=existing)
  item.schedule_tag = new_tag()
  item.sender_id = sender.id
  await session.flush()
  return item


def event_type(view: Component) -> str:
  """Component type of a scheduling message.

  Args:
    view: A VCALENDAR.

  Returns:
    E.g. `VEVENT`.
  """
  return ical.main_components(view)[0].name


async def _automatic_answer(session: AsyncSession, principal: DavPrincipal, view: Component, uid: str) -> str | None:
  if principal.booking_policy == BookingPolicy.MANUAL:
    return None
  if principal.booking_policy == BookingPolicy.ACCEPT_ALL:
    return 'ACCEPTED'
  return await _accept_if_free(session, principal, view, uid)


async def _accept_if_free(session: AsyncSession, principal: DavPrincipal, view: Component, uid: str) -> str | None:
  now = utcnow()
  calendar = await collections.default_calendar(session, principal)
  timezone = times.timezone_of(calendar.timezone if calendar is not None else None)
  try:
    wanted = await compute.run(ical.instances, view, now, now + BOOKING_HORIZON, timezone=timezone)
    if not wanted:
      return 'ACCEPTED'
    first, last = wanted[0].start, max(item.end for item in wanted)
    booked = await freebusy.busy_of(session, principal, first, last, exclude_uid=uid, with_availability=False)
    if _conflicts(wanted, booked):
      return 'DECLINED'
    outside = _conflicts(wanted, await freebusy.unavailable_of(session, principal, first, last))
  except ical.TooManyInstancesError:
    return 'DECLINED'  # nobody can tell whether it is free
  if not outside:
    return 'ACCEPTED'
  # outside the hours (RFC 7953 leaves this to the server, §6): a person answers themself; a room as it is set up
  if principal.kind not in ROOM_KINDS:
    return None
  return {OutsideHours.ACCEPT: 'ACCEPTED', OutsideHours.DECLINE: 'DECLINED', OutsideHours.ASK: None}[principal.outside_hours]


def _conflicts(wanted: list[ical.Instance], periods: list[freebusy.Period]) -> bool:
  return any(item.start < period.end and item.end > period.start for item in wanted for period in periods)


async def _deliver_cancel(session: AsyncSession, sender: DavPrincipal, recipient: str, old: Component, settings: DavSettings) -> None:
  principal = await principals.by_address(session, recipient)
  view = itip.view_for(old, recipient)
  if principal is None or view is None:
    return
  inbox, _status = await _inbox(session, sender, principal, Privilege.DELIVER_INVITE)
  if inbox is None:
    return
  event = ical.master_of(view)
  uid = event.value('UID')
  if not await quotas.is_flooding(session, sender, principal, settings):
    message = contentlines.serialize(itip.message(view, 'CANCEL', utcnow()))
    await items.store_message(session, inbox, message, uid, event.value('SUMMARY'), sender=sender, settings=settings)
  organizer = _organizer_of(sender)
  for item, calendar in await _objects_of(session, principal, uid):
    tree = ical.parse_tree(item.data)
    if item.schedule_tag is None or itip.organizers(tree) != {organizer}:
      continue
    seq = await items.lock_collection(session, calendar)
    itip.cancel(tree)
    changed = await items.store(session, calendar, item.name, contentlines.serialize(tree), seq=seq, settings=settings, existing=item)
    changed.schedule_tag = new_tag()
  await session.flush()


# --- attendee ---------------------------------------------------------------------------------------------------------


async def _answer(session: AsyncSession, owner: DavPrincipal, address: str, tree: Component, old: Component | None, *, settings: DavSettings) -> None:
  if old is not None and (name := itip.forbidden_change(tree, old)) is not None:
    raise calendar_condition('allowed-attendee-scheduling-object-change', f'only the organizer can change {name}')
  status = itip.changed_answers(tree, old, address)
  if not status:
    return
  delivered = await _deliver_reply(session, owner, address, tree, status, settings=settings)
  for item in ical.main_components(tree):
    if (prop := item.get('ORGANIZER')) is not None:
      prop.params['SCHEDULE-STATUS'] = [delivered]


async def _deliver_reply(session: AsyncSession, sender: DavPrincipal, address: str, tree: Component, status: dict[str, str], *, settings: DavSettings) -> str:
  organizer = await principals.by_address(session, next(iter(itip.organizers(tree))))
  if organizer is None:
    return NO_SUPPORT
  inbox, result = await _inbox(session, sender, organizer, Privilege.DELIVER_REPLY)
  if inbox is None:
    return result
  uid = ical.master_of(tree).value('UID')
  text = contentlines.serialize(itip.reply(tree, address, status, utcnow()))
  if not await quotas.is_flooding(session, sender, organizer, settings):
    await items.store_message(session, inbox, text, uid, ical.master_of(tree).value('SUMMARY'), sender=sender, settings=settings)
  for item, calendar in await _objects_of(session, organizer, uid):
    target = ical.parse_tree(item.data)
    if item.schedule_tag is None or itip.role_of(target, _address(organizer) or '') != Role.ORGANIZER:
      continue
    try:
      if not await compute.run(itip.apply_reply, target, address, status):
        continue
    except ical.TooManyInstancesError:
      continue  # answers for more instances than can be checked; the message is in the inbox
    seq = await items.lock_collection(session, calendar)
    # the schedule tag stays: an answer must not make the organizer's next change fail (RFC 6638 §3.2.10)
    await items.store(session, calendar, item.name, contentlines.serialize(target), seq=seq, settings=settings, existing=item)
  return result
