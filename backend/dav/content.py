"""The content of objects as a caller sees it: private events of other people only show when, not what."""

import dataclasses
from typing import TYPE_CHECKING

from backend.db.models import CollectionKind
from backend.ical import calendar as ical
from backend.ical import contentlines, retrieval, vcard
from backend.ical.contentlines import Component
from backend.services import compute
from backend.services.access import sees_details

if TYPE_CHECKING:
  from backend.dav.context import Context
  from backend.dav.privileges import Privilege
  from backend.dav.resources import Resource

CALENDAR_TYPE = 'text/calendar'
CARD_TYPE = 'text/vcard'


@dataclasses.dataclass(frozen=True, slots=True)
class Content:
  """One object.

  Attributes:
    text: Its data.
    etag: Its entity tag, without quotes.
    reduced: Details were hidden.
    tree: The parsed data, if it had to be parsed.
  """

  text: str
  etag: str
  reduced: bool = False
  tree: Component | None = None


def _hidden(data: str, etag: str) -> Content:
  # parsing, hiding the details and serialising again take time proportional to the object: in a thread, charged
  # to the budget of the request, so that a page of large objects cannot pin the worker
  with ical.charged():
    tree = ical.parse_tree(data)
    if not retrieval.is_private(tree):
      return Content(data, etag, tree=tree)
    hidden = retrieval.hide_details(tree)
    # another representation needs another tag, or a cache could mix them up
    return Content(contentlines.serialize(hidden), f'{etag}-busy', reduced=True, tree=hidden)


async def load(ctx: 'Context', resource: 'Resource') -> Content:
  """The content of an object for the caller.

  Args:
    ctx: The request.
    resource: An existing object.

  Returns:
    The content; empty if there is no object.
  """
  item, collection = resource.item, resource.collection
  if item is None or collection is None:
    return Content('', '')
  mask: Privilege = await ctx.privileges(resource)
  if collection.kind == CollectionKind.ADDRESSBOOK or sees_details(ctx.caller, collection, mask):
    return Content(item.data, item.etag)
  return await compute.run(_hidden, item.data, item.etag)


def media_type(resource: 'Resource') -> str:
  """Content type of an object (RFC 4791 §5.3.4, RFC 6352 §5.1).

  Args:
    resource: An existing object.

  Returns:
    The media type with its parameters.
  """
  if resource.item is None:
    return 'application/octet-stream'
  if resource.item.component == 'VCARD':
    return f'{CARD_TYPE}; charset=utf-8; version={vcard.version_of(resource.item.data)}'
  return f'{CALENDAR_TYPE}; charset=utf-8; component={resource.item.component.lower()}'
