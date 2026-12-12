"""WebDAV methods that control access: ACL (RFC 3744), locks (RFC 4918) and bindings (RFC 5842)."""

import datetime as dt
import re
import uuid

import fastapi
import sqlalchemy as sa

from backend.auth.principal import Principal
from backend.dav import methods, properties, resources, urls, xml
from backend.dav.context import Context, document
from backend.dav.errors import DavError
from backend.dav.privileges import BY_TAG, Privilege
from backend.dav.resources import Resource, ResourceKind
from backend.dav.xml import Element, dav, element, href
from backend.db.base import utcnow
from backend.db.models import Collection, DavPrincipal, GranteeKind, Lock
from backend.services import audit, collections, items, quotas

MAX_LOCKS = 50
MAX_LOCK_OWNER = 4096
_TIMEOUT = re.compile(r'Second-(\d{1,10})', re.IGNORECASE)


def _audit(ctx: Context, action: str, resource: Resource, details: dict[str, object]) -> None:
  actor = getattr(ctx.request.state, 'principal', None)
  audit.record(
    ctx.session,
    action,
    actor=actor if isinstance(actor, Principal) else None,
    request=ctx.request,
    target_type='collection' if resource.collection is not None else 'principal',
    target_label=resource.url,
    details=details,
  )


# --- ACL ----------------------------------------------------------------------------------------------------------------


async def _grantee(ctx: Context, node: Element) -> tuple[GranteeKind, DavPrincipal | None] | None:
  # None stands for the owner, whose access is fixed
  target = next(iter(node), None)
  match xml.name_of(target) if target is not None else '':
    case tag if tag == dav('all'):
      raise DavError(403, 'there is no access without an account: use DAV:authenticated', dav('allowed-principal'))
    case tag if tag == dav('authenticated'):
      return GranteeKind.AUTHENTICATED, None
    case tag if tag == dav('property') and target is not None and xml.child(target, dav('owner')) is not None:
      return None
    case tag if tag == dav('href'):
      try:
        found = await ctx.resolve(resources.path_of(xml.text_of(target)))
      except DavError as exc:
        raise DavError(403, 'unknown principal', dav('recognized-principal')) from exc
      if found.kind != ResourceKind.PRINCIPAL or found.principal is None:
        raise DavError(403, 'not a principal', dav('recognized-principal'))
      return GranteeKind.PRINCIPAL, found.principal
    case _:
      raise DavError(403, 'this kind of principal is not supported', dav('allowed-principal'))


def _granted(ace: Element) -> Privilege:
  grant = xml.child(ace, dav('grant'))
  if grant is None:
    raise DavError(403, 'access can only be granted', dav('grant-only'))
  mask = Privilege.NONE
  for privilege in xml.children(grant, dav('privilege')):
    for node in privilege:
      if xml.name_of(node) not in BY_TAG:
        raise DavError(403, f'unknown privilege {xml.name_of(node)}', dav('not-supported-privilege'))
      mask |= BY_TAG[xml.name_of(node)]
  return mask


async def acl(ctx: Context) -> fastapi.Response:
  """ACL (RFC 3744 §8.1): replaces the grants of a collection, or of everything a principal owns.

  Args:
    ctx: The request.

  Returns:
    200.

  Raises:
    DavError: 403 with the violated precondition.
  """
  root = ctx.xml(dav('acl'))
  resource = resources.existing(await ctx.resolve())
  if resource.kind not in {ResourceKind.COLLECTION, ResourceKind.PRINCIPAL, ResourceKind.HOME}:
    raise DavError(403, 'access is granted on calendars, address books and principals', dav('limited-number-of-aces'))
  await ctx.require(resource, Privilege.WRITE_ACL)
  await ctx.check_locks(resource)
  scope: Collection | DavPrincipal | None = resource.collection or resource.principal
  if scope is None:
    raise DavError(403, 'this resource has no access control list')

  wanted: dict[tuple[GranteeKind, uuid.UUID | None], tuple[DavPrincipal | None, Privilege]] = {}
  for ace in xml.children(root, dav('ace')):
    if xml.child(ace, dav('invert')) is not None:
      raise DavError(403, 'invert is not supported', dav('no-invert'))
    if xml.child(ace, dav('protected')) is not None or xml.child(ace, dav('inherited')) is not None:
      continue  # clients send back what they read; these entries cannot be changed here
    node = xml.child(ace, dav('principal'))
    if node is None:
      raise DavError(400, 'an ace needs a principal')
    mask = _granted(ace)
    grantee = await _grantee(ctx, node)
    if grantee is None:
      continue
    kind, principal = grantee
    key = (kind, principal.id if principal is not None else None)
    wanted[key] = (principal, wanted[key][1] | mask if key in wanted else mask)

  for grant in await collections.grants_on(ctx.session, scope):
    if (grant.grantee_kind, grant.grantee_id) not in wanted:
      await collections.set_grant(ctx.session, scope, grant.grantee_kind, grant.grantee, Privilege.NONE)
  for (kind, _id), (principal, mask) in wanted.items():
    await collections.set_grant(ctx.session, scope, kind, principal, mask)
  _audit(ctx, 'dav.acl', resource, {'grants': {principal.name if principal else kind.value: int(mask) for (kind, _id), (principal, mask) in wanted.items()}})
  return fastapi.Response(status_code=200)


# --- LOCK ---------------------------------------------------------------------------------------------------------------


def _expiry(ctx: Context) -> dt.datetime:
  longest = ctx.settings.dav.lock_timeout_seconds
  match = _TIMEOUT.search(ctx.header('timeout') or '')
  return utcnow() + dt.timedelta(seconds=min(int(match.group(1)), longest) if match is not None else longest)


def _lock_response(lock: Lock, root: str, status: int, *, with_token: bool) -> fastapi.Response:
  node = element(dav('prop'), element(dav('lockdiscovery'), properties.active_lock(lock, root, utcnow())))
  return document(node, status, headers={'Lock-Token': f'<{lock.token}>'} if with_token else None)


async def _refresh(ctx: Context, resource: Resource) -> fastapi.Response:
  tokens = ctx.submitted_tokens()
  lock = next((item for item in await ctx.active_locks(resource) if item.token in tokens and item.principal_id == ctx.own_principal_id()), None)
  if lock is None:
    raise DavError(412, 'no such lock', dav('lock-token-matches-request-uri'))
  lock.expires_at = _expiry(ctx)
  return _lock_response(lock, resource.url, 200, with_token=False)


async def lock(ctx: Context) -> fastapi.Response:
  """LOCK (RFC 4918 §9.10) on an existing object or collection.

  Args:
    ctx: The request.

  Returns:
    The lock.

  Raises:
    DavError: 423 if another lock is in the way, 409 for a free URL (empty calendar objects cannot exist).
  """
  resource = await ctx.resolve()
  if resource.kind == ResourceKind.UNMAPPED or (resource.kind == ResourceKind.ITEM and resource.item is None):
    raise DavError(409, 'only existing resources can be locked')
  if resource.kind not in {ResourceKind.ITEM, ResourceKind.COLLECTION}:
    raise DavError(403, 'this resource cannot be locked')
  await ctx.require(resource, Privilege.WRITE_CONTENT)
  if not ctx.body.strip():
    return await _refresh(ctx, resource)

  info = ctx.xml(dav('lockinfo'))
  scope, kind = xml.child(info, dav('lockscope')), xml.child(info, dav('locktype'))
  if scope is None or kind is None or xml.child(kind, dav('write')) is None:
    raise DavError(422, 'only write locks are supported')
  exclusive = xml.child(scope, dav('shared')) is None
  depth = ctx.depth(default='infinity')
  if depth == '1':
    raise DavError(400, 'a lock has Depth 0 or infinity')
  collection = resource.need_collection()
  infinite = depth == 'infinity' and resource.kind == ResourceKind.COLLECTION
  await items.lock_collection(ctx.session, collection)  # two LOCK requests must not both find the resource free
  await ctx.check_conditions(resource)
  blocking = await ctx.active_locks(resource)
  if infinite:
    query = sa.select(Lock).where(Lock.collection_id == collection.id, Lock.item_name.is_not(None), Lock.expires_at > utcnow())
    blocking += (await ctx.session.scalars(query)).all()
  if any(exclusive or other.exclusive for other in blocking):
    raise DavError(423, 'the resource is locked', dav('no-conflicting-lock'), content=(href(resource.url),))
  if len(blocking) >= MAX_LOCKS:
    raise quotas.exceeded('there are too many locks')
  owner = xml.child(info, dav('owner'))
  if owner is not None and len(xml.to_text(owner)) > MAX_LOCK_OWNER:
    raise quotas.exceeded('the lock owner is too long')
  created = Lock(
    token=f'urn:uuid:{uuid.uuid4()}',
    collection_id=collection.id,
    item_name=resource.name if resource.kind == ResourceKind.ITEM else None,
    infinite=infinite,
    exclusive=exclusive,
    principal_id=ctx.own_principal_id(),
    owner_xml=xml.to_text(owner) if owner is not None else '',
    expires_at=_expiry(ctx),
  )
  ctx.session.add(created)
  await ctx.session.flush()
  return _lock_response(created, resource.url, 200, with_token=True)


async def unlock(ctx: Context) -> fastapi.Response:
  """UNLOCK (RFC 4918 §9.11) by the holder, or by whoever has `DAV:unlock`.

  Args:
    ctx: The request.

  Returns:
    204.

  Raises:
    DavError: 400 without Lock-Token, 409 for a token of another resource.
  """
  resource = resources.existing(await ctx.resolve())
  token = (ctx.header('lock-token') or '').strip('<> ')
  if not token:
    raise DavError(400, 'the Lock-Token header is missing')
  mask = await ctx.require(resource, Privilege.READ_CONTENT)
  found = next((item for item in await ctx.active_locks(resource) if item.token == token), None)
  if found is None:
    raise DavError(409, 'this lock is not on the resource', dav('lock-token-matches-request-uri'))
  if found.principal_id != ctx.own_principal_id() and not mask & Privilege.UNLOCK:
    raise ctx.denied(resource, Privilege.UNLOCK)
  await ctx.session.delete(found)
  return fastapi.Response(status_code=204)


# --- BIND ---------------------------------------------------------------------------------------------------------------


async def _home(ctx: Context, privilege: Privilege) -> Resource:
  home = await ctx.resolve()
  if home.kind != ResourceKind.HOME or home.principal is None or home.home is None:
    raise DavError(403, 'bindings are made in a calendar or address book home', dav('binding-allowed'))
  await ctx.require(home, privilege)
  return home


def _segment(root: Element) -> str:
  segment = xml.text_of(xml.child(root, dav('segment')))
  if not segment:
    raise DavError(400, 'the segment is missing')
  return collections.check_name(resources.decode_path(f'{urls.ROOT}{segment}')[0])


async def bind(ctx: Context) -> fastapi.Response:
  """BIND (RFC 5842 §4): show a shared collection in the own home.

  Args:
    ctx: The request.

  Returns:
    201, or 200 if it was bound already.

  Raises:
    DavError: 403 or 409 if that is not possible.
  """
  root = ctx.xml(dav('bind'))
  home = await _home(ctx, Privilege.BIND)
  segment = _segment(root)
  source = await ctx.resolve(resources.path_of(xml.text_of(xml.child(root, dav('href')))))
  if source.kind != ResourceKind.COLLECTION or source.collection is None or home.principal is None or source.home != home.home:
    raise DavError(403, 'only calendars and address books can be bound, in the matching home', dav('binding-allowed'))
  mask = await ctx.privileges(source)
  if not mask & Privilege.READ:
    raise ctx.denied(source, Privilege.READ_CONTENT)
  bound = {row.collection_id for row in await collections.bindings_of(ctx.session, home.principal)}
  if source.collection.id in bound:
    raise DavError(409, 'the collection is already bound here', dav('cycle-allowed'))
  await quotas.check_bindings(ctx.session, home.principal, ctx.settings.dav)
  await collections.bind(ctx.session, home.principal, source.collection, segment)
  return fastapi.Response(status_code=201, headers={'Location': f'{home.url}{urls.quote(segment)}/'})


async def unbind(ctx: Context) -> fastapi.Response:
  """UNBIND (RFC 5842 §5): remove a member of a home; an own collection is deleted with its last binding.

  Args:
    ctx: The request.

  Returns:
    200.

  Raises:
    DavError: 409 `DAV:unbind-source-exists` if there is no such member.
  """
  root = ctx.xml(dav('unbind'))
  home = await _home(ctx, Privilege.UNBIND)
  member = await ctx.resolve(f'{home.url}{urls.quote(_segment(root))}/')
  if member.kind != ResourceKind.COLLECTION:
    raise DavError(409, 'no such member', dav('unbind-source-exists'))
  await methods.delete_collection(ctx, member)
  return fastapi.Response(status_code=200)


async def rebind(ctx: Context) -> fastapi.Response:
  """REBIND (RFC 5842 §6): rename a member of a home.

  Args:
    ctx: The request.

  Returns:
    201.
  """
  root = ctx.xml(dav('rebind'))
  home = await _home(ctx, Privilege.BIND)
  source = resources.existing(await ctx.resolve(resources.path_of(xml.text_of(xml.child(root, dav('href'))))))
  return await methods.move_to(ctx, source, f'{home.url}{urls.quote(_segment(root))}/')
