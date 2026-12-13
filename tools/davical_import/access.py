"""Translates DAViCal's access rules.

A grant on a collection *replaces* what the owner granted for everything in DAViCal, also if it allows less. In horae all
grants add up. Copying the grants one by one would therefore give some people more than they had; where the sum differs,
the collection gets grants person by person instead.
"""

import dataclasses
from collections.abc import Iterable, Mapping

from backend.dav.privileges import LEVEL_PRIVILEGES, AccessLevel, Privilege

# DAViCal's bits (privilege names of RFC 3744, RFC 4791 and RFC 6638)
_BITS = {
  1: Privilege.READ_CONTENT,
  2: Privilege.WRITE_PROPERTIES,
  4: Privilege.WRITE_CONTENT,
  8: Privilege.UNLOCK,
  16: Privilege.READ_ACL,
  32: Privilege.READ_PRIVILEGES,
  64: Privilege.BIND,
  128: Privilege.UNBIND,
  256: Privilege.WRITE_ACL,
  512: Privilege.READ_FREE_BUSY,
  1024: Privilege.DELIVER_INVITE,
  2048: Privilege.DELIVER_REPLY,
  4096: Privilege.QUERY_FREEBUSY,
  8192: Privilege.SEND_INVITE,
  16384: Privilege.SEND_REPLY,
  32768: Privilege.SEND_FREEBUSY,
}
_ALL_BITS = sum(_BITS)
_CONTENT = Privilege.READ | Privilege.WRITE | Privilege.UNLOCK | Privilege.READ_ACL | Privilege.READ_PRIVILEGES | Privilege.WRITE_ACL


def privileges_of(bits: int) -> Privilege:
  """Translate a DAViCal privilege mask.

  Whoever can read or write also gets what the sharing levels of horae add to that (e.g. seeing the own privileges, and
  changing meetings on behalf of the owner), so that the usual DAViCal grants become ordinary levels.

  Args:
    bits: The mask.

  Returns:
    The privileges.
  """
  if bits & _ALL_BITS == _ALL_BITS:
    return Privilege.ALL
  mask = Privilege.NONE
  for bit, privilege in _BITS.items():
    if bits & bit:
      mask |= privilege
  for level in (AccessLevel.FREE_BUSY, AccessLevel.READ, AccessLevel.WRITE):
    needed = LEVEL_PRIVILEGES[level] & (Privilege.READ | Privilege.WRITE)
    if mask & needed == needed:
      mask |= LEVEL_PRIVILEGES[level]
  return mask


def on_content(mask: Privilege) -> Privilege:
  """The part of a mask that matters for a calendar or address book.

  Args:
    mask: The privileges.

  Returns:
    Without the scheduling privileges that only concern inbox and outbox; nothing if there is no access to the content.
  """
  if mask == Privilege.ALL:
    return mask
  if not mask & _CONTENT:
    return Privilege.NONE
  mask &= ~(Privilege.DELIVER_INVITE | Privilege.DELIVER_REPLY | Privilege.SEND_FREEBUSY)
  return mask if mask & Privilege.READ_FREE_BUSY else mask & ~Privilege.QUERY_FREEBUSY


@dataclasses.dataclass(frozen=True, slots=True)
class Rules:
  """Grants of DAViCal on a collection or on everything of an owner.

  Attributes:
    grants: Privileges by grantee (principal id); an entry without privileges counts, it takes access away.
    default: Privileges of everybody else; None (collections only) = those of the owner apply.
  """

  grants: Mapping[int, Privilege]
  default: Privilege | None = None


@dataclasses.dataclass(slots=True)
class Grants:
  """Grants of horae on one scope.

  Attributes:
    everyone: For everybody with an account.
    principals: By principal id.
    person_by_person: The grants were worked out for each person, because the sum of the original ones differs.
  """

  everyone: Privilege = Privilege.NONE
  principals: dict[int, Privilege] = dataclasses.field(default_factory=dict)
  person_by_person: bool = False


def _union(masks: Iterable[Privilege]) -> Privilege:
  result = Privilege.NONE
  for mask in masks:
    result |= mask
  return result


def in_davical(identities: frozenset[int], collection: Rules, owner: Rules) -> Privilege:
  """What somebody other than the owner may do with a collection in DAViCal.

  Args:
    identities: Principal ids of the person and of the groups they belong to.
    collection: The rules of the collection.
    owner: The rules of its owner.

  Returns:
    The privileges.
  """
  direct = [mask for grantee, mask in collection.grants.items() if grantee in identities]
  if direct:
    return _union(direct)
  if collection.default is not None:
    return collection.default
  return _union([owner.default or Privilege.NONE, *(mask for grantee, mask in owner.grants.items() if grantee in identities)])


def in_horae(identities: frozenset[int], grants: Grants) -> Privilege:
  """What somebody may do with a collection in horae.

  Args:
    identities: Principal ids of the person and of the groups they belong to.
    grants: The grants on the collection.

  Returns:
    The privileges.
  """
  return _union([grants.everyone, *(mask for grantee, mask in grants.principals.items() if grantee in identities)])


def translate(collection: Rules, owner: Rules, people: Mapping[int, frozenset[int]]) -> Grants:
  """Grants that give everybody exactly the access to a collection they had in DAViCal.

  Args:
    collection: The rules of the collection.
    owner: The rules of its owner.
    people: Everybody but the owner: their identities by principal id.

  Returns:
    The grants.
  """
  if collection.default is not None:
    grants = Grants(collection.default, dict(collection.grants))
  else:
    grants = Grants(owner.default or Privilege.NONE, {**owner.grants, **collection.grants})
  wanted = {person: in_davical(identities, collection, owner) for person, identities in people.items()}
  if any(in_horae(people[person], grants) != mask for person, mask in wanted.items()):
    # what everybody gets also applies to accounts created later: never more than DAViCal gave to everybody
    everyone = grants.everyone
    for mask in wanted.values():
      everyone &= mask
    grants = Grants(everyone, {person: mask for person, mask in wanted.items() if mask != everyone}, person_by_person=True)
  grants.principals = {grantee: mask for grantee, mask in grants.principals.items() if mask}
  return grants
