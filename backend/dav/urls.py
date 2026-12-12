"""URLs of the DAV tree.

/dav/                                    root
/dav/principals/<principal>/             principals
/dav/calendars/<principal>/              calendar home: calendars, bound calendars, inbox and outbox
/dav/calendars/<principal>/<calendar>/<object>
/dav/addressbooks/<principal>/           address book home
/dav/addressbooks/<principal>/<address book>/<object>
"""

import urllib.parse

from backend.db.models import Collection, CollectionKind, DavPrincipal

ROOT = '/dav/'
PRINCIPALS = f'{ROOT}principals/'
CALENDARS = f'{ROOT}calendars/'
ADDRESSBOOKS = f'{ROOT}addressbooks/'


def quote(segment: str) -> str:
  """Percent-encode one path segment.

  Args:
    segment: The decoded segment.

  Returns:
    The encoded segment.
  """
  return urllib.parse.quote(segment, safe="!$&'()*+,;=:@~-._")


def principal_url(principal: DavPrincipal) -> str:
  """URL of a principal.

  Args:
    principal: The principal.

  Returns:
    The path.
  """
  return f'{PRINCIPALS}{quote(principal.name)}/'


def home_url(principal: DavPrincipal, kind: CollectionKind) -> str:
  """URL of a principal's calendar or address book home.

  Args:
    principal: The principal.
    kind: Any kind found in that home.

  Returns:
    The path.
  """
  base = ADDRESSBOOKS if kind == CollectionKind.ADDRESSBOOK else CALENDARS
  return f'{base}{quote(principal.name)}/'


def collection_url(collection: Collection) -> str:
  """URL of a collection in its owner's home.

  Args:
    collection: The collection.

  Returns:
    The path.
  """
  return f'{home_url(collection.owner, collection.kind)}{quote(collection.name)}/'
