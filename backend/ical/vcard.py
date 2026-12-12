"""Validation of address objects (RFC 6352 §5.1) and conversion between vCard 3.0 and 4.0."""

import dataclasses
import re

from backend.ical import contentlines
from backend.ical.contentlines import Component, Prop

VERSIONS = ('3.0', '4.0')
MAX_UID_LENGTH = 1000
BINARY_PROPS = ('PHOTO', 'LOGO', 'SOUND', 'KEY')
# Apple's groups in vCard 3.0 and the standard properties of vCard 4.0
GROUP_PROPS = {'X-ADDRESSBOOKSERVER-KIND': 'KIND', 'X-ADDRESSBOOKSERVER-MEMBER': 'MEMBER'}
_VERSION = re.compile(r'^VERSION[^:\r\n]*:\s*([0-9.]+)', re.MULTILINE | re.IGNORECASE)
_DATA_URI = re.compile(r'^data:([^;,]*);base64,(.*)$', re.DOTALL)


class InvalidCardError(ValueError):
  """The data is not a valid address object."""


@dataclasses.dataclass(frozen=True, slots=True)
class AddressObject:
  """A validated vCard.

  Attributes:
    uid: Its UID.
    version: `3.0` or `4.0`.
    summary: Formatted name.
    card: The parsed content lines.
  """

  uid: str
  version: str
  summary: str
  card: Component


def parse_card(text: str) -> Component:
  """Read stored data.

  Args:
    text: A vCard.

  Returns:
    The VCARD.

  Raises:
    InvalidCardError: If it is not exactly one VCARD.
  """
  try:
    roots = contentlines.parse(text)
  except contentlines.ContentLineError as exc:
    raise InvalidCardError(str(exc)) from exc
  if len(roots) != 1 or roots[0].name != 'VCARD':
    raise InvalidCardError('expected exactly one VCARD')
  return roots[0]


def version_of(text: str) -> str:
  """Version of a stored vCard, without parsing it.

  Args:
    text: A valid vCard.

  Returns:
    `3.0` or `4.0`.
  """
  match = _VERSION.search(text)
  return str(match.group(1)) if match is not None else VERSIONS[0]


def validate(text: str) -> AddressObject:
  """Check an address object before it is stored.

  Args:
    text: The data.

  Returns:
    The object with what is indexed about it.

  Raises:
    InvalidCardError: Saying what is wrong.
  """
  try:
    contentlines.check_characters(text)
  except contentlines.ContentLineError as exc:
    raise InvalidCardError(str(exc)) from exc
  card = parse_card(text)
  version = card.value('VERSION').strip()
  if version not in VERSIONS:
    raise InvalidCardError('only vCard 3.0 and 4.0 are supported')
  if card.get('FN') is None:
    raise InvalidCardError('FN is missing')
  if version == '3.0' and card.get('N') is None:
    raise InvalidCardError('N is missing (required in vCard 3.0)')
  uid = card.value('UID').strip()
  if not uid or len(card.all('UID')) != 1:
    raise InvalidCardError('exactly one UID is required')
  if len(uid) > MAX_UID_LENGTH:
    raise InvalidCardError('the UID is too long')
  return AddressObject(uid, version, card.value('FN')[:500], card)


def _to_v4(prop: Prop) -> Prop:
  params = {name: list(values) for name, values in prop.params.items() if name not in {'CHARSET', 'ENCODING'}}
  value = prop.value
  types = [item.lower() for values in params.pop('TYPE', []) for item in values.split(',')]
  if prop.name in BINARY_PROPS and (prop.param('ENCODING') or '').lower() in {'b', 'base64'}:
    media = 'image' if prop.name in {'PHOTO', 'LOGO'} else 'audio' if prop.name == 'SOUND' else 'application'
    value = f'data:{media}/{types[0] if types else "octet-stream"};base64,{value}'
    types = []
    params.pop('VALUE', None)
  if 'pref' in types:
    types.remove('pref')
    params['PREF'] = ['1']
  types = [item for item in types if item not in {'internet', 'x400'}]
  if types:
    params['TYPE'] = types
  return Prop(GROUP_PROPS.get(prop.name, prop.name), value, params, prop.group)


def _to_v3(prop: Prop) -> Prop:
  params = {name: list(values) for name, values in prop.params.items() if name not in {'ALTID', 'PID', 'MEDIATYPE'}}
  value = prop.value
  if params.pop('PREF', None) is not None:
    params.setdefault('TYPE', []).append('pref')
  match = _DATA_URI.match(value) if prop.name in BINARY_PROPS else None
  if match is not None:
    value = match.group(2)
    params.pop('VALUE', None)
    params.update({'ENCODING': ['b'], 'TYPE': [(match.group(1).rpartition('/')[2] or 'octet-stream').upper()]})
  names = {standard: apple for apple, standard in GROUP_PROPS.items()}
  return Prop(names.get(prop.name, prop.name), value, params, prop.group)


def convert(card: Component, version: str) -> Component:
  """Convert a vCard to another version (names, preferences, types, embedded images and groups).

  Args:
    card: The vCard.
    version: `3.0` or `4.0`.

  Returns:
    The converted card; the same object if it already has that version.
  """
  if card.value('VERSION').strip() == version:
    return card
  change = _to_v4 if version == '4.0' else _to_v3
  result = Component('VCARD', [change(prop) for prop in card.props if prop.name != 'VERSION'])
  result.props.insert(0, Prop('VERSION', version))
  if version == '3.0' and result.get('N') is None:
    result.props.append(Prop('N', f'{contentlines.escape(result.value("FN"))};;;;'))
  return result


def select(card: Component, names: frozenset[tuple[str, bool]] | None) -> Component:
  """Partial retrieval (`CARDDAV:address-data` with `CARDDAV:prop`).

  Args:
    card: The vCard.
    names: Upper-case names to keep and whether to omit their value; None = everything.

  Returns:
    The reduced card.
  """
  if names is None:
    return card
  wanted = dict(names)
  props = [Prop(prop.name, '' if wanted[prop.name] else prop.value, prop.params, prop.group) for prop in card.props if prop.name in wanted]
  return Component('VCARD', props)
