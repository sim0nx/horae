"""Principals, calendars, address books and everything attached to them."""

import datetime as dt
import enum
import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy import orm

from backend.dav.privileges import Privilege
from backend.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, enum_column, utcnow


class DavPrincipalKind(enum.StrEnum):
  """What a principal stands for; mapped to the iCalendar CUTYPE (RFC 5545 §3.2.3).

  Attributes:
    INDIVIDUAL: A user.
    GROUP: A user group.
    RESOURCE: A bookable thing (beamer, car).
    ROOM: A bookable room.
    SERVICE: A service account.
  """

  INDIVIDUAL = 'individual'
  GROUP = 'group'
  RESOURCE = 'resource'
  ROOM = 'room'
  SERVICE = 'service'


class BookingPolicy(enum.StrEnum):
  """How invitations to a principal are answered without a person.

  Attributes:
    MANUAL: Nothing is answered automatically.
    ACCEPT_FREE: Accept when free, decline conflicts (rooms and resources).
    ACCEPT_ALL: Always accept.
  """

  MANUAL = 'manual'
  ACCEPT_FREE = 'accept-free'
  ACCEPT_ALL = 'accept-all'


class OutsideHours(enum.StrEnum):
  """How a room or resource that accepts when free answers a request outside its hours (its availability, RFC 7953).

  No standard defines it: RFC 7953 §6 leaves the use of availability in scheduling open.

  Attributes:
    ACCEPT: Accept when free, as within the hours.
    ASK: Leave the answer to the people who manage it, who are notified.
    DECLINE: Decline.
  """

  ACCEPT = 'accept'
  ASK = 'ask'
  DECLINE = 'decline'


class CollectionKind(enum.StrEnum):
  """Kinds of collections.

  Attributes:
    CALENDAR: RFC 4791 calendar collection.
    ADDRESSBOOK: RFC 6352 address book collection.
    INBOX: RFC 6638 scheduling inbox.
    OUTBOX: RFC 6638 scheduling outbox.
  """

  CALENDAR = 'calendar'
  ADDRESSBOOK = 'addressbook'
  INBOX = 'inbox'
  OUTBOX = 'outbox'


class GranteeKind(enum.StrEnum):
  """Whom a grant is for (RFC 3744 §5.5.1).

  Attributes:
    PRINCIPAL: One principal (a group grant covers its members).
    AUTHENTICATED: Everyone with an account. (There is no `DAV:all`: nothing is accessible without one.)
  """

  PRINCIPAL = 'principal'
  AUTHENTICATED = 'authenticated'


class DavPrincipal(UUIDPrimaryKeyMixin, TimestampMixin, Base):
  """A WebDAV principal (RFC 3744): owns collections and receives grants.

  Attributes:
    name: URL segment, unique.
    kind: What it stands for.
    display_name: `DAV:displayname`.
    description: What it is for.
    email: Calendar user address (`mailto:`), lower case; unique, so a scheduling message has one recipient.
    user_id: The user, for individuals.
    group_id: The user group, for groups.
    service_account_id: The service account, for services.
    booking_policy: Automatic answers to invitations.
    outside_hours: With `accept-free`, the answer to a request outside its availability.
    default_calendar_id: Where invitations are stored; None = the oldest calendar.
  """

  __tablename__ = 'principal'

  name: orm.Mapped[str] = orm.mapped_column(sa.String(64), unique=True)
  kind: orm.Mapped[DavPrincipalKind] = orm.mapped_column(enum_column(DavPrincipalKind, 'principal_kind'))
  display_name: orm.Mapped[str] = orm.mapped_column(sa.String(200))
  description: orm.Mapped[str] = orm.mapped_column(sa.String(500), default='')
  email: orm.Mapped[str | None] = orm.mapped_column(sa.String(320), unique=True)
  user_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(sa.ForeignKey('user.id', ondelete='CASCADE'), unique=True)
  group_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(sa.ForeignKey('user_group.id', ondelete='CASCADE'), unique=True)
  service_account_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(sa.ForeignKey('service_account.id', ondelete='CASCADE'), unique=True)
  booking_policy: orm.Mapped[BookingPolicy] = orm.mapped_column(enum_column(BookingPolicy, 'booking_policy'), default=BookingPolicy.MANUAL)
  outside_hours: orm.Mapped[OutsideHours] = orm.mapped_column(
    enum_column(OutsideHours, 'outside_hours'), default=OutsideHours.ASK, server_default=OutsideHours.ASK.value
  )
  default_calendar_id: orm.Mapped[uuid.UUID | None]  # no foreign key: principal and collection would reference each other


class Collection(UUIDPrimaryKeyMixin, TimestampMixin, Base):
  """A calendar, an address book or a scheduling inbox/outbox.

  Attributes:
    owner_id: The owning principal.
    kind: What it holds.
    name: URL segment, unique per owner and kind.
    display_name: `DAV:displayname`.
    description: `CALDAV:calendar-description` / `CARDDAV:addressbook-description`.
    color: `#RRGGBB` (Apple's `calendar-color`).
    sort_order: Order among the owner's collections (Apple's `calendar-order`).
    components: Allowed component types of a calendar (`CALDAV:supported-calendar-component-set`).
    timezone: `CALDAV:calendar-timezone`: an iCalendar object with one VTIMEZONE.
    transparent: Does not count for free/busy (`CALDAV:schedule-calendar-transp`).
    availability: Of an inbox: `CALDAV:calendar-availability` (RFC 7953 §7.2.4), an iCalendar object with one
      VAVAILABILITY; it counts for the free/busy time of the owner.
    sync_seq: Number of the last change; every change of a member increments it.
    sync_floor: Changes up to this number may have been forgotten; older sync tokens are invalid.
    owner: The owning principal.
  """

  __tablename__ = 'collection'
  __table_args__ = (sa.UniqueConstraint('owner_id', 'kind', 'name'),)

  owner_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('principal.id', ondelete='CASCADE'))
  kind: orm.Mapped[CollectionKind] = orm.mapped_column(enum_column(CollectionKind, 'collection_kind'))
  name: orm.Mapped[str] = orm.mapped_column(sa.String(200))
  display_name: orm.Mapped[str] = orm.mapped_column(sa.String(200), default='')
  description: orm.Mapped[str] = orm.mapped_column(sa.Text, default='')
  color: orm.Mapped[str | None] = orm.mapped_column(sa.String(9))
  sort_order: orm.Mapped[int] = orm.mapped_column(default=0)
  components: orm.Mapped[Any] = orm.mapped_column(sa.JSON, default=list)
  timezone: orm.Mapped[str | None] = orm.mapped_column(sa.Text)
  transparent: orm.Mapped[bool] = orm.mapped_column(default=False)
  availability: orm.Mapped[str | None] = orm.mapped_column(sa.Text)
  sync_seq: orm.Mapped[int] = orm.mapped_column(sa.BigInteger, default=0)
  sync_floor: orm.Mapped[int] = orm.mapped_column(sa.BigInteger, default=0)

  owner: orm.Mapped[DavPrincipal] = orm.relationship(lazy='joined')


class Item(UUIDPrimaryKeyMixin, TimestampMixin, Base):
  """A calendar or address object, stored exactly as received.

  Attributes:
    collection_id: The collection.
    name: URL segment, unique in the collection.
    uid: UID of the object; unique per calendar or address book (enforced when writing, inboxes may repeat it).
    component: Main component: VEVENT, VTODO, VJOURNAL, VFREEBUSY, VAVAILABILITY or VCARD.
    data: The object.
    etag: Strong entity tag (without quotes).
    schedule_tag: `CALDAV:schedule-tag` of scheduling objects (without quotes).
    summary: SUMMARY or FN, for lists and search.
    first_start: Start of the first instance (UTC); None = matches every time range.
    last_end: End of the last instance (UTC); None = endless or unknown.
    seq: Number of the last change in the collection (see `Collection.sync_seq`).
    size: Bytes of `data`.
    sender_id: Who sent it, if it was not stored by its owner: a scheduling message or the event of an invitation.
  """

  __tablename__ = 'item'
  __table_args__ = (
    sa.UniqueConstraint('collection_id', 'name'),
    sa.Index('ix_item_collection_uid', 'collection_id', 'uid'),
    sa.Index('ix_item_collection_seq', 'collection_id', 'seq'),
    sa.Index('ix_item_collection_range', 'collection_id', 'first_start', 'last_end'),
    sa.Index('ix_item_uid', 'uid'),
    sa.Index('ix_item_sender', 'sender_id', 'created_at'),
  )

  collection_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('collection.id', ondelete='CASCADE'))
  name: orm.Mapped[str] = orm.mapped_column(sa.String(255))
  uid: orm.Mapped[str] = orm.mapped_column(sa.String(1000))
  component: orm.Mapped[str] = orm.mapped_column(sa.String(16))
  data: orm.Mapped[str] = orm.mapped_column(sa.Text)
  etag: orm.Mapped[str] = orm.mapped_column(sa.String(64))
  schedule_tag: orm.Mapped[str | None] = orm.mapped_column(sa.String(64))
  summary: orm.Mapped[str] = orm.mapped_column(sa.String(500), default='')
  first_start: orm.Mapped[dt.datetime | None]
  last_end: orm.Mapped[dt.datetime | None]
  seq: orm.Mapped[int] = orm.mapped_column(sa.BigInteger)
  size: orm.Mapped[int]
  sender_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(sa.ForeignKey('principal.id', ondelete='SET NULL'))


class Tombstone(Base):
  """A removed member, remembered for `DAV:sync-collection` (RFC 6578).

  Attributes:
    collection_id: The collection.
    name: URL segment of the removed member.
    seq: Number of the change that removed it.
    deleted_at: When it was removed.
  """

  __tablename__ = 'tombstone'

  collection_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('collection.id', ondelete='CASCADE'), primary_key=True)
  name: orm.Mapped[str] = orm.mapped_column(sa.String(255), primary_key=True)
  seq: orm.Mapped[int] = orm.mapped_column(sa.BigInteger)
  deleted_at: orm.Mapped[dt.datetime] = orm.mapped_column(default=utcnow, index=True)


class Grant(UUIDPrimaryKeyMixin, TimestampMixin, Base):
  """Privileges on one collection, or on everything a principal owns.

  Attributes:
    collection_id: The collection, if the grant is for one.
    owner_id: The principal, if the grant is for everything it owns.
    grantee_kind: Whom the grant is for.
    grantee_id: The principal, for `principal` grants.
    privileges: Bit mask of `backend.dav.privileges.Privilege`.
    grantee: The principal the grant is for.
  """

  __tablename__ = 'dav_grant'
  __table_args__ = (
    sa.CheckConstraint('(collection_id IS NULL) != (owner_id IS NULL)', name='exactly_one_scope'),
    sa.CheckConstraint("(grantee_kind = 'principal') = (grantee_id IS NOT NULL)", name='grantee_matches_kind'),
    sa.UniqueConstraint('collection_id', 'grantee_kind', 'grantee_id'),
    sa.UniqueConstraint('owner_id', 'grantee_kind', 'grantee_id'),
  )

  collection_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(sa.ForeignKey('collection.id', ondelete='CASCADE'))
  owner_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(sa.ForeignKey('principal.id', ondelete='CASCADE'))
  grantee_kind: orm.Mapped[GranteeKind] = orm.mapped_column(enum_column(GranteeKind, 'grantee_kind'))
  grantee_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(sa.ForeignKey('principal.id', ondelete='CASCADE'), index=True)
  privileges: orm.Mapped[int]

  grantee: orm.Mapped[DavPrincipal | None] = orm.relationship(foreign_keys=[grantee_id], lazy='joined')

  @property
  def mask(self) -> Privilege:
    """The granted privileges.

    Returns:
      The mask.
    """
    return Privilege(self.privileges)


class Binding(UUIDPrimaryKeyMixin, TimestampMixin, Base):
  """A collection of someone else shown in a principal's home (RFC 5842), so that clients find it.

  The binding itself gives no access: that comes from the grants.

  Attributes:
    principal_id: In whose home it appears.
    kind: Calendar or address book (which home).
    name: URL segment in that home.
    collection_id: The bound collection.
    display_name: Own name for it; None = the collection's.
    color: Own colour; None = the collection's.
    collection: The bound collection.
  """

  __tablename__ = 'binding'
  __table_args__ = (sa.UniqueConstraint('principal_id', 'kind', 'name'), sa.UniqueConstraint('principal_id', 'collection_id'))

  principal_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('principal.id', ondelete='CASCADE'))
  kind: orm.Mapped[CollectionKind] = orm.mapped_column(enum_column(CollectionKind, 'binding_kind'))
  name: orm.Mapped[str] = orm.mapped_column(sa.String(200))
  collection_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('collection.id', ondelete='CASCADE'), index=True)
  display_name: orm.Mapped[str | None] = orm.mapped_column(sa.String(200))
  color: orm.Mapped[str | None] = orm.mapped_column(sa.String(9))

  collection: orm.Mapped[Collection] = orm.relationship(lazy='joined')


class FreeBusyLink(UUIDPrimaryKeyMixin, Base):
  """The free/busy address of a calendar, switched on by its owner; only the SHA-256 of its secret is stored.

  Attributes:
    collection_id: The calendar.
    token_hash: SHA-256 of the secret.
    created_at: When it was switched on.
    collection: The calendar.
  """

  __tablename__ = 'free_busy_link'

  collection_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('collection.id', ondelete='CASCADE'), unique=True)
  token_hash: orm.Mapped[str] = orm.mapped_column(sa.String(64), unique=True)
  created_at: orm.Mapped[dt.datetime] = orm.mapped_column(default=utcnow)

  collection: orm.Mapped[Collection] = orm.relationship(lazy='joined')


class DeadProperty(UUIDPrimaryKeyMixin, Base):
  """A property a client stored with PROPPATCH that the server does not interpret (RFC 4918 §4.1).

  Attributes:
    collection_id: The collection it belongs to, or
    item_id: the object it belongs to.
    name: Clark name.
    value: The serialised property element.
  """

  __tablename__ = 'dead_property'
  __table_args__ = (
    sa.CheckConstraint('(collection_id IS NULL) != (item_id IS NULL)', name='exactly_one_resource'),
    sa.UniqueConstraint('collection_id', 'name'),
    sa.UniqueConstraint('item_id', 'name'),
  )

  collection_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(sa.ForeignKey('collection.id', ondelete='CASCADE'))
  item_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(sa.ForeignKey('item.id', ondelete='CASCADE'))
  name: orm.Mapped[str] = orm.mapped_column(sa.String(500))
  value: orm.Mapped[str] = orm.mapped_column(sa.Text)


class MessageCount(Base):
  """Scheduling messages one sender delivered to one recipient per day.

  The counter survives the trimming of the inbox: deleting messages does not make room again (the flood limit of
  `services.quotas.is_flooding`).

  Attributes:
    sender_id: Who sent.
    recipient_id: Who receives.
    day: The UTC day.
    count: Messages delivered that day.
  """

  __tablename__ = 'message_count'

  sender_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('principal.id', ondelete='CASCADE'), primary_key=True)
  recipient_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('principal.id', ondelete='CASCADE'), primary_key=True)
  day: orm.Mapped[dt.date] = orm.mapped_column(sa.Date, primary_key=True)
  count: orm.Mapped[int] = orm.mapped_column(default=1)


class Lock(Base):
  """A WebDAV write lock (RFC 4918 §6) on a collection or one of its members.

  Attributes:
    token: Lock token (`urn:uuid:...`).
    collection_id: The collection.
    item_name: The locked member (it may not exist yet); None = the collection itself.
    infinite: Depth infinity: covers all members of the collection.
    exclusive: Exclusive or shared.
    principal_id: Who holds it.
    owner_xml: Content of `DAV:owner` as given by the client.
    expires_at: When it times out.
  """

  __tablename__ = 'dav_lock'

  token: orm.Mapped[str] = orm.mapped_column(sa.String(64), primary_key=True)
  collection_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('collection.id', ondelete='CASCADE'), index=True)
  item_name: orm.Mapped[str | None] = orm.mapped_column(sa.String(255))
  infinite: orm.Mapped[bool] = orm.mapped_column(default=False)
  exclusive: orm.Mapped[bool] = orm.mapped_column(default=True)
  principal_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('principal.id', ondelete='CASCADE'))
  owner_xml: orm.Mapped[str] = orm.mapped_column(sa.Text, default='')
  expires_at: orm.Mapped[dt.datetime]
