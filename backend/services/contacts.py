"""Contacts for the web UI: vCards as plain fields, changed without losing what the UI does not know."""

import dataclasses
import re
import uuid
from collections.abc import Iterable

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.dav.errors import DavError
from backend.dav.privileges import Privilege
from backend.db.base import utcnow
from backend.db.models import Collection, CollectionKind, Item
from backend.ical import contentlines, times, vcard
from backend.ical.contentlines import Component, Prop
from backend.services import items, locks, quotas
from backend.settings import DavSettings

NEW_CARD_VERSION = '3.0'  # the version every client understands
_DATE = re.compile(r'^(\d{4})-?(\d{2})-?(\d{2})')
_NOT_TYPES = frozenset({'PREF', 'INTERNET', 'VOICE'})


@dataclasses.dataclass(frozen=True, slots=True)
class Typed:
  """A value with its type (home, work, cell, ...).

  Attributes:
    value: The value.
    type: Lower-case type, '' if none.
  """

  value: str
  type: str = ''


@dataclasses.dataclass(frozen=True, slots=True)
class Address:
  """A postal address.

  Attributes:
    type: Lower-case type, '' if none.
    street: Street and number.
    city: Town.
    region: State or province.
    postal_code: Postal code.
    country: Country.
  """

  type: str = ''
  street: str = ''
  city: str = ''
  region: str = ''
  postal_code: str = ''
  country: str = ''


@dataclasses.dataclass(frozen=True, slots=True)
class ContactData:
  """The editable fields of a contact.

  Attributes:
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
  """

  full_name: str
  given_name: str = ''
  family_name: str = ''
  nickname: str = ''
  organization: str = ''
  title: str = ''
  emails: tuple[Typed, ...] = ()
  phones: tuple[Typed, ...] = ()
  addresses: tuple[Address, ...] = ()
  urls: tuple[Typed, ...] = ()
  birthday: str = ''
  note: str = ''
  categories: tuple[str, ...] = ()


def _parts(value: str, separator: str = ';') -> list[str]:
  return [contentlines.unescape(item).strip() for item in re.split(rf'(?<!\\){separator}', value)]


def _join(parts: Iterable[str]) -> str:
  return ';'.join(contentlines.escape(part) for part in parts)


def _type(prop: Prop) -> str:
  types = [item.strip().upper() for value in prop.params.get('TYPE', ()) for item in value.split(',')]
  return next((item.lower() for item in types if item and item not in _NOT_TYPES), '')


def _plain(prop: Prop) -> str:
  value = prop.text.strip()
  return value.removeprefix('tel:').removeprefix('mailto:')


def _typed(card: Component, name: str) -> tuple[Typed, ...]:
  return tuple(Typed(_plain(prop), _type(prop)) for prop in card.all(name) if _plain(prop))


def _address(prop: Prop) -> Address:
  # RFC 6350 §6.3.1: po box; extended address; street; locality; region; code; country
  parts = [*_parts(prop.value), *[''] * 7][:7]
  return Address(_type(prop), '\n'.join(item for item in (parts[0], parts[1], parts[2]) if item), parts[3], parts[4], parts[5], parts[6])


def read(card: Component) -> ContactData:
  """The fields of a card.

  Args:
    card: The VCARD.

  Returns:
    The fields.
  """
  name = card.get('N')
  family, given = [*_parts(name.value), '', ''][:2] if name is not None else ('', '')
  organization = card.get('ORG')
  birthday = _DATE.match(card.value('BDAY').strip())
  return ContactData(
    full_name=card.value('FN').strip(),
    given_name=given,
    family_name=family,
    nickname=card.value('NICKNAME'),
    organization=_parts(organization.value)[0] if organization is not None else '',
    title=card.value('TITLE'),
    emails=_typed(card, 'EMAIL'),
    phones=_typed(card, 'TEL'),
    addresses=tuple(_address(prop) for prop in card.all('ADR')),
    urls=_typed(card, 'URL'),
    birthday='-'.join(birthday.groups()) if birthday is not None else '',
    note=card.value('NOTE'),
    categories=tuple(item for prop in card.all('CATEGORIES') for item in _parts(prop.value, ',') if item),
  )


def photo_of(card: Component) -> str | None:
  """The picture as data URI, if it is embedded.

  Args:
    card: The VCARD.

  Returns:
    The URI; None without an embedded picture (external ones are not loaded: they would reveal who looks at the card).
  """
  prop = card.get('PHOTO')
  if prop is None:
    return None
  value = re.sub(r'\s', '', prop.value)
  kind = (prop.param('TYPE') or 'jpeg').lower().removeprefix('image/')
  if not value.startswith('data:'):
    value = f'data:image/{kind};base64,{value}'
  return value if re.fullmatch(r'data:image/(jpeg|jpg|png|gif|webp);base64,[A-Za-z0-9+/=]+', value) else None


def _set_text(card: Component, name: str, text: str) -> None:
  if text.strip():
    card.set(name, contentlines.escape(text.strip()), dict(prop.params) if (prop := card.get(name)) is not None else {})
  else:
    card.remove(name)


def _set_list(card: Component, name: str, props: list[Prop]) -> None:
  # entries that did not change keep their parameters and group (labels of Apple's address book)
  old = card.all(name)
  card.remove(name)
  for prop in props:
    same = next((item for item in old if _plain(item) == _plain(prop) and _type(item) == _type(prop)), None)
    card.props.append(same or prop)


def write(card: Component, data: ContactData) -> None:
  """Set the fields of a card.

  Args:
    card: The VCARD, changed in place.
    data: The fields.

  Raises:
    DavError: 422 without a name or with an invalid birthday.
  """
  full_name = data.full_name.strip() or ' '.join(item for item in (data.given_name.strip(), data.family_name.strip()) if item) or data.organization.strip()
  if not full_name:
    raise DavError(422, 'a contact needs a name')
  if data.birthday and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', data.birthday):
    raise DavError(422, 'the birthday is written YYYY-MM-DD')
  before = read(card)
  card.set('FN', contentlines.escape(full_name))
  name = card.get('N')
  rest = [*_parts(name.value), '', '', '', '', ''][2:5] if name is not None else ['', '', '']
  card.set('N', _join([data.family_name.strip(), data.given_name.strip(), *rest]))
  for key, text in (('NICKNAME', data.nickname), ('TITLE', data.title), ('NOTE', data.note)):
    _set_text(card, key, text)
  if data.organization != before.organization:
    units = _parts(prop.value)[1:] if (prop := card.get('ORG')) is not None else []
    if data.organization.strip():
      card.set('ORG', _join([data.organization.strip(), *units]))
    else:
      card.remove('ORG')

  def params(kind: str) -> dict[str, list[str]]:
    return {'TYPE': [kind.upper()]} if kind else {}

  _set_list(card, 'EMAIL', [Prop('EMAIL', contentlines.escape(item.value.strip()), params(item.type)) for item in data.emails if item.value.strip()])
  _set_list(card, 'TEL', [Prop('TEL', contentlines.escape(item.value.strip()), params(item.type)) for item in data.phones if item.value.strip()])
  _set_list(card, 'URL', [Prop('URL', item.value.strip(), params(item.type)) for item in data.urls if item.value.strip()])
  if data.addresses != before.addresses:
    card.remove('ADR')
    for item in data.addresses:
      parts = ['', '', item.street, item.city, item.region, item.postal_code, item.country]
      if any(parts):
        card.props.append(Prop('ADR', _join(parts), params(item.type)))
  if data.birthday != before.birthday:
    _set_text(card, 'BDAY', data.birthday if card.value('VERSION') == '3.0' else data.birthday.replace('-', ''))
  card.remove('CATEGORIES')
  if data.categories:
    card.props.append(Prop('CATEGORIES', ','.join(contentlines.escape(item) for item in data.categories)))
  card.set('REV', times.format_utc(utcnow()))


async def search(session: AsyncSession, books: list[Collection], text: str, *, offset: int, limit: int) -> tuple[list[tuple[uuid.UUID, int]], int]:
  """Cards of some address books.

  Args:
    session: The database session.
    books: The address books.
    text: Only cards containing this text (in any field); '' = all.
    offset: Page start.
    limit: Page size.

  Returns:
    Ids and sizes of the cards of the page, ordered by name (for `items.by_id`), and the number of all matches.
  """
  query = sa.select(Item).where(Item.collection_id.in_([book.id for book in books]))
  if text.strip():
    needle = text.strip().lower()
    query = query.where(sa.or_(sa.func.lower(Item.summary).contains(needle, autoescape=True), sa.func.lower(Item.data).contains(needle, autoescape=True)))
  total = await session.scalar(sa.select(sa.func.count()).select_from(query.subquery())) or 0
  page = query.with_only_columns(Item.id, Item.size).order_by(sa.func.lower(Item.summary), Item.id).offset(offset).limit(limit)
  return [(row[0], row[1]) for row in (await session.execute(page)).all()], total


async def save(
  session: AsyncSession, collection: Collection, mask: Privilege, data: ContactData, *, settings: DavSettings, item: Item | None = None, etag: str | None = None
) -> Item:
  """Create or change a contact.

  Args:
    session: The database session.
    collection: The address book.
    mask: The caller's privileges on it.
    data: The fields.
    settings: DAV settings.
    item: The card to change; None = a new one.
    etag: The version the change is based on.

  Returns:
    The stored card.

  Raises:
    DavError: 403 without the privilege, 412 if the card was changed meanwhile.
  """
  if collection.kind != CollectionKind.ADDRESSBOOK or not mask & (Privilege.WRITE_CONTENT if item is not None else Privilege.BIND):
    raise DavError(403, 'you cannot change this address book')
  seq = await items.lock_collection(session, collection)
  await locks.check(session, collection, item.name if item is not None else '', membership=item is None)
  usage = await quotas.usage(session, collection.owner_id, settings)
  if item is None:
    uid = str(uuid.uuid4())
    card = Component('VCARD', [Prop('VERSION', NEW_CARD_VERSION), Prop('UID', uid)])
    write(card, data)
    return await items.store(session, collection, f'{uid}.vcf', contentlines.serialize(card), seq=seq, settings=settings, existing=None, usage=usage)
  current = await items.find(session, collection, item.name)
  if current is None:
    raise DavError(404, 'the contact was deleted meanwhile')
  if etag is not None and current.etag != etag:
    raise DavError(412, 'the contact was changed meanwhile; reload it')
  card = vcard.parse_card(current.data)
  write(card, data)
  return await items.store(session, collection, current.name, contentlines.serialize(card), seq=seq, settings=settings, existing=current, usage=usage)
