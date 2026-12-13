"""What the method handlers get: the request, its caller and helpers for preconditions and responses."""

import dataclasses
import re
import uuid
from collections.abc import AsyncIterator

import fastapi
import fastapi.responses
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.principal import Principal
from backend.dav import resources, xml
from backend.dav.errors import DavError, need_privileges
from backend.dav.privileges import PRIVILEGE_TREE, Privilege
from backend.dav.resources import Resource, ResourceKind
from backend.dav.xml import Element, dav
from backend.db.models import Item, Lock
from backend.services import audit, items
from backend.services import locks as locks_service
from backend.services.access import Caller
from backend.settings import Settings

_PREFER = re.compile(r'([A-Za-z0-9-]+)(?:\s*=\s*"?([^",;]*)"?)?')
_IF_LIST = re.compile(r'(?:<([^>]*)>\s*)?((?:\([^)]*\)\s*)+)')
MAX_IF_HEADER = 4096  # these expressions take quadratic time on nonsense
_IF_CONDITION = re.compile(r'(Not\s+)?(?:<([^>]+)>|\[([^\]]+)\])', re.IGNORECASE)


def _etags(header: str) -> list[str]:
  return [match.group(0) for match in re.finditer(r'(?:W/)?"[^"]*"|\*', header)]


@dataclasses.dataclass(slots=True)
class Context:
  """State of one DAV request.

  Attributes:
    request: The HTTP request.
    session: The database session; committed when the handler succeeds.
    settings: Application settings.
    caller: Who acts.
    body: The request body.
  """

  request: fastapi.Request
  session: AsyncSession
  settings: Settings
  caller: Caller
  body: bytes

  def header(self, name: str) -> str | None:
    """A request header.

    Args:
      name: Its name.

    Returns:
      The stripped value, if present.
    """
    value = self.request.headers.get(name)
    return value.strip() if value is not None else None

  @property
  def raw_path(self) -> str:
    """The request path as sent (still percent-encoded).

    Returns:
      The path.
    """
    raw = self.request.scope.get('raw_path')
    return bytes(raw).partition(b'?')[0].decode('ascii', 'replace') if isinstance(raw, bytes) else self.request.url.path

  def prefers(self, name: str, value: str = '') -> bool:
    """Whether the Prefer header (RFC 7240) has a preference.

    Args:
      name: Preference name.
      value: Its value.

    Returns:
      True if given.
    """
    return any(found[0].lower() == name and found[1].strip().lower() == value for found in _PREFER.findall(self.header('prefer') or ''))

  def depth(self, *, default: str) -> str:
    """The Depth header.

    Args:
      default: Value if the header is missing.

    Returns:
      `0`, `1` or `infinity`.

    Raises:
      DavError: 400 for another value.
    """
    value = (self.header('depth') or default).lower()
    if value not in {'0', '1', 'infinity'}:
      raise DavError(400, 'invalid Depth header')
    return value

  def xml(self, *expected: str) -> Element:
    """The request body as XML.

    Args:
      *expected: Clark names the root element may have.

    Returns:
      The root element.

    Raises:
      DavError: 400 for malformed, 422 for unexpected XML.
    """
    try:
      root = xml.parse(self.body)
    except xml.XmlError as exc:
      raise DavError(400, str(exc)) from exc
    if expected and xml.name_of(root) not in expected:
      raise DavError(422, f'unexpected request element {xml.name_of(root)}')
    return root

  async def resolve(self, raw_path: str | None = None) -> Resource:
    """Find a resource.

    Args:
      raw_path: Percent-encoded path; None = the request URL.

    Returns:
      The resource.
    """
    return await resources.resolve(self.session, self.raw_path if raw_path is None else raw_path)

  async def resolve_target(self, raw_path: str | None = None) -> Resource:
    """Find the place where something is to be stored.

    Args:
      raw_path: Percent-encoded path; None = the request URL.

    Returns:
      The resource.

    Raises:
      DavError: 409 if the collection it would be in does not exist (RFC 4918 §9.7.1, §9.8.5).
    """
    try:
      return await self.resolve(raw_path)
    except DavError as exc:
      raise DavError(409, exc.message) if exc.status == 404 else exc from exc

  async def privileges(self, resource: Resource) -> Privilege:
    """The caller's privileges on a resource.

    Args:
      resource: The resource.

    Returns:
      The privileges.
    """
    return await resources.privileges(self.session, self.caller, resource)

  async def require(self, resource: Resource, privilege: Privilege) -> Privilege:
    """Refuse the request unless the caller holds privileges.

    Args:
      resource: The resource.
      privilege: What is needed.

    Returns:
      All privileges of the caller on the resource.

    Raises:
      DavError: 403 `DAV:need-privileges`.
    """
    mask = await self.privileges(resource)
    if mask & privilege != privilege:
      raise self.denied(resource, privilege & ~mask)
    return mask

  def denied(self, resource: Resource, missing: Privilege) -> DavError:
    """The error for missing privileges.

    Args:
      resource: The resource.
      missing: What is missing.

    Returns:
      403 `DAV:need-privileges`.
    """
    nodes = [PRIVILEGE_TREE, *PRIVILEGE_TREE.children, *(node for child in PRIVILEGE_TREE.children for node in child.children)]
    tag = next((node.tag for node in reversed(nodes) if node.mask & missing == missing and node.mask != Privilege.ALL), PRIVILEGE_TREE.tag)
    return need_privileges(resource.url, tag)

  # --- locks and conditional headers -----------------------------------------------------------------------------------

  async def active_locks(self, resource: Resource) -> list[Lock]:
    """Locks that cover a resource.

    Args:
      resource: A collection or an object.

    Returns:
      Unexpired locks on it, and locks of infinite depth on its collection.
    """
    if resource.collection is None:
      return []
    return await locks_service.covering(self.session, resource.collection, resource.name if resource.kind == ResourceKind.ITEM else None)

  def _if_header(self) -> str | None:
    value = self.header('if')
    if value is not None and len(value) > MAX_IF_HEADER:
      raise DavError(400, 'the If header is too long')
    return value

  def submitted_tokens(self) -> set[str]:
    """State tokens in the If header.

    Returns:
      The tokens.
    """
    return {match[1] for match in _IF_CONDITION.findall(self._if_header() or '') if match[1]}

  async def check_locks(self, resource: Resource, *, membership: bool = False) -> None:
    """Refuse a change of a locked resource unless its lock token was submitted by the holder.

    Args:
      resource: What is changed.
      membership: A member is added or removed, which also needs the lock of the collection.

    Raises:
      DavError: 423 `DAV:lock-token-submitted`.
    """
    locks = await self.active_locks(resource)
    if membership and resource.kind == ResourceKind.ITEM and resource.collection is not None:
      parent = Resource(ResourceKind.COLLECTION, resource.url.rpartition('/')[0] + '/', collection=resource.collection)
      locks += await self.active_locks(parent)
    if not locks:
      return
    tokens = self.submitted_tokens()
    if not any(lock.token in tokens and lock.principal_id == self.caller.principal.id for lock in locks):
      raise DavError(423, 'the resource is locked', dav('lock-token-submitted'), content=(xml.href(resource.url),))

  async def check_conditions(self, resource: Resource) -> None:
    """Evaluate If-Match, If-None-Match, If and If-Schedule-Tag-Match.

    Args:
      resource: The current state of the target.

    Raises:
      DavError: 412 if a condition fails (304 for reads).
    """
    tag = f'"{await self.etag(resource)}"' if resource.item is not None else None
    exists = resource.item is not None if resource.kind == ResourceKind.ITEM else resource.kind != ResourceKind.UNMAPPED
    if_match, if_none_match = self.header('if-match'), self.header('if-none-match')
    if if_match is not None and not (exists if '*' in _etags(if_match) else tag in _etags(if_match)):
      raise DavError(412, 'If-Match does not hold')
    if if_none_match is not None and (
      exists if '*' in _etags(if_none_match) else tag is not None and tag in [item.removeprefix('W/') for item in _etags(if_none_match)]
    ):
      raise DavError(304 if self.request.method in {'GET', 'HEAD'} else 412, 'If-None-Match does not hold', headers={'ETag': tag} if tag is not None else None)
    schedule_tag = self.header('if-schedule-tag-match')
    if schedule_tag is not None and (resource.item is None or schedule_tag != f'"{resource.item.schedule_tag}"'):
      raise DavError(412, 'If-Schedule-Tag-Match does not hold')
    if_header = self._if_header()
    if if_header is not None and not await self._if_holds(if_header, resource):
      raise DavError(412, 'the If header does not hold')

  @property
  def actor(self) -> Principal | None:
    """The authenticated principal of the request, for the audit log.

    Returns:
      The principal, if the request carries one.
    """
    found = getattr(self.request.state, 'principal', None)
    return found if isinstance(found, Principal) else None

  def audit(self, action: str, resource: Resource, details: dict[str, object] | None = None) -> None:
    """Record a successful DAV action in the audit log, in this request's transaction (a failed request loses it).

    Args:
      action: What was done (e.g. `dav.lock`).
      resource: What it was done to.
      details: Extra context (never secrets).
    """
    audit.record(
      self.session,
      action,
      actor=self.actor,
      request=self.request,
      target_type='collection' if resource.collection is not None else 'principal',
      target_label=resource.url,
      details=details,
    )

  async def _if_holds(self, header: str, resource: Resource) -> bool:
    # RFC 4918 §10.4: lists are alternatives, the conditions of one list must all hold
    found = _IF_LIST.findall(header)
    if not found:
      raise DavError(400, 'invalid If header')
    for tag, lists in found:
      target = resource
      if tag:
        try:
          target = await self.resolve(resources.path_of(tag))
        except DavError:
          target = Resource(ResourceKind.UNMAPPED, tag)
        # the etag and the locks of a resource the caller may not read would be an oracle across accounts, and
        # parsing it costs; without the privilege the conditions of this list simply do not hold
        if target.kind != ResourceKind.UNMAPPED and not (await self.privileges(target) & Privilege.READ_CONTENT):
          continue
      for group in re.findall(r'\(([^)]*)\)', lists):
        if await self._list_holds(group, target):
          return True
    return False

  async def _list_holds(self, group: str, target: Resource) -> bool:
    states = {lock.token for lock in await self.active_locks(target)}
    if target.kind == ResourceKind.COLLECTION and target.collection is not None:
      states.add(items.sync_token(target.collection))
    tag = f'"{await self.etag(target)}"' if target.item is not None else None
    conditions = _IF_CONDITION.findall(group)
    return bool(conditions) and all(((token in states) if token else entity == tag) != bool(negated) for negated, token, entity in conditions)

  async def etag(self, resource: Resource) -> str | None:
    """The entity tag of an object as the caller sees it.

    Args:
      resource: An object.

    Returns:
      The tag without quotes.
    """
    from backend.dav import content  # noqa: PLC0415  # content builds on the context

    return (await content.load(self, resource)).etag if resource.item is not None else None

  def own_principal_id(self) -> uuid.UUID:
    """The caller's principal.

    Returns:
      Its id.
    """
    return self.caller.principal.id


def unauthorized(realm: str, message: str = 'authentication required') -> DavError:
  """401 with a Basic challenge (RFC 7617).

  Args:
    realm: The realm.
    message: What is wrong.

  Returns:
    The error.
  """
  return DavError(401, message, headers={'WWW-Authenticate': f'Basic realm="{realm}", charset="UTF-8"'})


def document(node: Element, status: int = 207, headers: dict[str, str] | None = None) -> fastapi.Response:
  """An XML response.

  Args:
    node: The root element.
    status: HTTP status.
    headers: Extra headers.

  Returns:
    The response.
  """
  return fastapi.Response(xml.to_bytes(node), status, headers, media_type=xml.MEDIA_TYPE)


class SessionStream(fastapi.responses.StreamingResponse):
  """A streamed answer that still reads from the database session of its request.

  The dispatcher (`api.dav`) commits as usual, but closes the session only when the last byte is sent.
  """


def streamed_document(parts: AsyncIterator[list[Element]], headers: dict[str, str] | None = None) -> SessionStream:
  """A 207 multistatus sent while its responses are still being produced.

  Args:
    parts: Lists of `DAV:response` elements; they may use the session of the request.
    headers: Extra headers.

  Returns:
    The response.
  """
  return SessionStream(xml.streamed_multistatus(parts), 207, headers, media_type=xml.MEDIA_TYPE)


def quoted(tag: str | None) -> str:
  """An entity tag as it appears in headers and properties.

  Args:
    tag: The tag.

  Returns:
    The quoted tag.
  """
  return f'"{tag}"'


def require_item(resource: Resource) -> Item:
  """The object of a resource.

  Args:
    resource: The resource.

  Returns:
    The object.

  Raises:
    DavError: 404 if there is none.
  """
  if resource.item is None:
    raise DavError(404, 'not found')
  return resource.item
