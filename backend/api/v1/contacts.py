"""Contacts of the own and shared address books."""

import datetime as dt
import uuid
from typing import Annotated

import fastapi
import pydantic

from backend.api import state as app_state
from backend.api.v1.access import CurrentCaller, collection_of, item_of
from backend.api.v1.schemas import Strict
from backend.dav.errors import DavError
from backend.dav.privileges import Privilege
from backend.db.engine import DbSession
from backend.db.models import Collection, CollectionKind, Item
from backend.ical import vcard
from backend.services import access, items, locks
from backend.services import contacts as contact_service
from backend.services.contacts import Address, ContactData, Typed

router = fastapi.APIRouter(prefix='/contacts', tags=['contacts'])

Short = Annotated[str, pydantic.StringConstraints(strip_whitespace=True, max_length=500)]
Kind = Annotated[str, pydantic.StringConstraints(strip_whitespace=True, to_lower=True, pattern=r'^[a-z0-9-]{0,30}$')]


class TypedValue(Strict):
  """A value with its type.

  Attributes:
    value: The value.
    type: E.g. home, work, cell; '' = none.
  """

  value: Short
  type: Kind = ''


class AddressValue(Strict):
  """A postal address.

  Attributes:
    type: E.g. home, work; '' = none.
    street: Street and number.
    city: Town.
    region: State or province.
    postal_code: Postal code.
    country: Country.
  """

  type: Kind = ''
  street: Short = ''
  city: Short = ''
  region: Short = ''
  postal_code: Short = ''
  country: Short = ''


class ContactFields(Strict):
  """The fields of a contact.

  Attributes:
    full_name: Display name; '' = made from the other names.
    given_name: First name.
    family_name: Last name.
    nickname: Nickname.
    organization: Company.
    title: Job title.
    emails: E-mail addresses.
    phones: Telephone numbers.
    addresses: Postal addresses.
    urls: Web pages.
    birthday: `YYYY-MM-DD`, '' if unknown.
    note: Notes.
    categories: Tags.
  """

  full_name: Short = ''
  given_name: Short = ''
  family_name: Short = ''
  nickname: Short = ''
  organization: Short = ''
  title: Short = ''
  emails: list[TypedValue] = pydantic.Field(default_factory=list, max_length=200)
  phones: list[TypedValue] = pydantic.Field(default_factory=list, max_length=200)
  addresses: list[AddressValue] = pydantic.Field(default_factory=list, max_length=200)
  urls: list[TypedValue] = pydantic.Field(default_factory=list, max_length=200)
  birthday: Short = ''
  note: Annotated[str, pydantic.StringConstraints(max_length=20_000)] = ''
  categories: list[Short] = pydantic.Field(default_factory=list, max_length=200)

  def data(self) -> ContactData:
    """Convert for the service.

    Returns:
      The fields.
    """
    return ContactData(
      full_name=self.full_name,
      given_name=self.given_name,
      family_name=self.family_name,
      nickname=self.nickname,
      organization=self.organization,
      title=self.title,
      emails=tuple(Typed(item.value, item.type) for item in self.emails),
      phones=tuple(Typed(item.value, item.type) for item in self.phones),
      addresses=tuple(Address(item.type, item.street, item.city, item.region, item.postal_code, item.country) for item in self.addresses),
      urls=tuple(Typed(item.value, item.type) for item in self.urls),
      birthday=self.birthday,
      note=self.note,
      categories=tuple(dict.fromkeys(item for item in self.categories if item)),
    )


class ContactCreate(ContactFields):
  """A new contact.

  Attributes:
    collection_id: The address book.
  """

  collection_id: uuid.UUID


class ContactUpdate(ContactFields):
  """New fields of a contact.

  Attributes:
    etag: The version the change is based on; a newer one is not overwritten (412).
  """

  etag: str | None = None


class TypedOut(pydantic.BaseModel):
  """A value with its type.

  Attributes:
    value: The value.
    type: Its type, '' if none.
  """

  value: str
  type: str


class AddressOut(pydantic.BaseModel):
  """A postal address.

  Attributes:
    type: Its type, '' if none.
    street: Street and number.
    city: Town.
    region: State or province.
    postal_code: Postal code.
    country: Country.
  """

  type: str
  street: str
  city: str
  region: str
  postal_code: str
  country: str


class ContactOut(pydantic.BaseModel):
  """A contact.

  Attributes:
    item_id: The stored card.
    collection_id: Its address book.
    etag: Version.
    can_edit: The caller may change it.
    full_name: Display name.
    given_name: First name.
    family_name: Last name.
    nickname: Nickname.
    organization: Company.
    title: Job title.
    emails: E-mail addresses.
    phones: Telephone numbers.
    addresses: Postal addresses.
    urls: Web pages.
    birthday: `YYYY-MM-DD`, '' if unknown.
    note: Notes.
    categories: Tags.
    photo: The picture as data URI, if it is embedded (not in lists).
    updated_at: Last change.
  """

  item_id: uuid.UUID
  collection_id: uuid.UUID
  etag: str
  can_edit: bool
  full_name: str
  given_name: str
  family_name: str
  nickname: str
  organization: str
  title: str
  emails: list[TypedOut]
  phones: list[TypedOut]
  addresses: list[AddressOut]
  urls: list[TypedOut]
  birthday: str
  note: str
  categories: list[str]
  photo: str | None
  updated_at: dt.datetime


class ContactPage(pydantic.BaseModel):
  """A page of contacts.

  Attributes:
    items: The contacts of this page.
    total: Number of matching contacts.
  """

  items: list[ContactOut]
  total: int


def _present(item: Item, mask: Privilege, *, with_photo: bool) -> ContactOut:
  card = vcard.parse_card(item.data)
  data = contact_service.read(card)
  return ContactOut(
    item_id=item.id,
    collection_id=item.collection_id,
    etag=item.etag,
    can_edit=bool(mask & Privilege.WRITE_CONTENT),
    full_name=data.full_name,
    given_name=data.given_name,
    family_name=data.family_name,
    nickname=data.nickname,
    organization=data.organization,
    title=data.title,
    emails=[TypedOut(value=row.value, type=row.type) for row in data.emails],
    phones=[TypedOut(value=row.value, type=row.type) for row in data.phones],
    addresses=[
      AddressOut(type=row.type, street=row.street, city=row.city, region=row.region, postal_code=row.postal_code, country=row.country) for row in data.addresses
    ],
    urls=[TypedOut(value=row.value, type=row.type) for row in data.urls],
    birthday=data.birthday,
    note=data.note,
    categories=list(data.categories),
    photo=contact_service.photo_of(card) if with_photo else None,
    updated_at=item.updated_at,
  )


def _audited(request: fastapi.Request, item: Item, collection: Collection) -> Item:
  request.state.audit_target = ('contact', str(item.id), f'{collection.owner.name}/{collection.display_name}')
  return item


@router.get('')
async def list_contacts(
  *,
  session: DbSession,
  caller: CurrentCaller,
  q: Annotated[str, fastapi.Query(max_length=200)] = '',
  collection: Annotated[list[uuid.UUID] | None, fastapi.Query()] = None,
  offset: Annotated[int, fastapi.Query(ge=0)] = 0,
  limit: Annotated[int, fastapi.Query(ge=1, le=500)] = 100,
) -> ContactPage:
  """Contacts, optionally filtered by text in any field.

  Args:
    session: The database session.
    caller: The caller.
    q: Text to search for.
    collection: Only these address books; default: all the caller can see.
    offset: Page start.
    limit: Page size.

  Returns:
    A page of contacts, by name.
  """
  books = {
    row.id: (row, mask)
    for row, mask in await access.accessible(session, caller)
    if row.kind == CollectionKind.ADDRESSBOOK and mask & Privilege.READ_CONTENT and (collection is None or row.id in collection)
  }
  page, total = await contact_service.search(session, [row for row, _mask in books.values()], q, offset=offset, limit=limit)
  found: list[ContactOut] = []
  async for part in items.by_id(session, page):  # cards may hold large pictures, which the list leaves out
    found += [_present(row, books[row.collection_id][1], with_photo=False) for row in part]
  return ContactPage(items=found, total=total)


@router.post('', status_code=201)
async def create_contact(body: ContactCreate, request: fastapi.Request, session: DbSession, caller: CurrentCaller) -> ContactOut:
  """Create a contact.

  Args:
    body: The contact.
    request: The current request.
    session: The database session.
    caller: The caller.

  Returns:
    The contact.
  """
  collection, mask = await collection_of(session, caller, body.collection_id, Privilege.BIND)
  item = await contact_service.save(session, collection, mask, body.data(), settings=app_state.settings(request).dav)
  return _present(_audited(request, item, collection), mask, with_photo=True)


@router.get('/{item_id}')
async def get_contact(item_id: uuid.UUID, session: DbSession, caller: CurrentCaller) -> ContactOut:
  """One contact, with its picture.

  Args:
    item_id: The stored card.
    session: The database session.
    caller: The caller.

  Returns:
    The contact.
  """
  item, _collection, mask = await item_of(session, caller, item_id, CollectionKind.ADDRESSBOOK)
  return _present(item, mask, with_photo=True)


@router.put('/{item_id}')
async def update_contact(item_id: uuid.UUID, body: ContactUpdate, request: fastapi.Request, session: DbSession, caller: CurrentCaller) -> ContactOut:
  """Change a contact; fields the web UI does not know stay as they are.

  Args:
    item_id: The stored card.
    body: The new fields.
    request: The current request.
    session: The database session.
    caller: The caller.

  Returns:
    The contact.
  """
  item, collection, mask = await item_of(session, caller, item_id, CollectionKind.ADDRESSBOOK)
  _audited(request, item, collection)
  changed = await contact_service.save(session, collection, mask, body.data(), settings=app_state.settings(request).dav, item=item, etag=body.etag)
  return _present(changed, mask, with_photo=True)


@router.delete('/{item_id}', status_code=204)
async def delete_contact(item_id: uuid.UUID, request: fastapi.Request, session: DbSession, caller: CurrentCaller) -> None:
  """Delete a contact.

  Args:
    item_id: The stored card.
    request: The current request.
    session: The database session.
    caller: The caller.

  Raises:
    DavError: 403 without the privilege, 404 if it is gone already.
  """
  item, collection, mask = await item_of(session, caller, item_id, CollectionKind.ADDRESSBOOK)
  _audited(request, item, collection)
  if not mask & Privilege.UNBIND:
    raise DavError(403, 'you cannot change this address book')
  seq = await items.lock_collection(session, collection)
  await locks.check(session, collection, item.name, membership=True)
  current = await items.find(session, collection, item.name)
  if current is None:
    raise DavError(404, 'not found')
  await items.delete(session, collection, current, seq=seq)
