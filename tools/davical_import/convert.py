"""Creates the content of a DAViCal database in horae."""

import collections as std_collections
import csv
import dataclasses
import io
import os
import pathlib
import re
import secrets
import urllib.parse
import uuid

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.permissions import BuiltinRole
from backend.dav.errors import DavError
from backend.dav.privileges import Privilege
from backend.db.models import (
  BookingPolicy,
  Collection,
  CollectionKind,
  DavPrincipal,
  DavPrincipalKind,
  Grant,
  GranteeKind,
  Group,
  Item,
  User,
  UserStatus,
)
from backend.ical import calendar as ical
from backend.ical import itip, times
from backend.services import audit, collections, groups, items, principals, scheduling, transfer, users
from backend.services.principals import DEFAULT_COMPONENTS, free_name, slugify
from backend.settings import DavSettings
from tools.davical_import.access import Rules, on_content, translate
from tools.davical_import.source import DavicalDatabase, Kind, Source, SourceCollection, SourceItem, SourcePrincipal

_COLOR = 'http://apple.com/ns/ical/:calendar-color'
_ORDER = 'http://apple.com/ns/ical/:calendar-order'
_COMPONENTS = 'urn:ietf:params:xml:ns:caldav:supported-calendar-component-set'
_DESCRIPTIONS = ('urn:ietf:params:xml:ns:caldav:calendar-description', 'urn:ietf:params:xml:ns:carddav:addressbook-description')
_MAX_LISTED = 20
_MAX_GROUP_NAME = 64


@dataclasses.dataclass(frozen=True, slots=True)
class Options:
  """Choices of the administrator.

  Attributes:
    email_domain: For accounts without a usable e-mail address: `<username>@<domain>`; '' = report them.
    admins: Administrators of DAViCal become administrators of horae.
    passwords: A new CSV file with a one-time password for every new account; None = accounts without a password.
    rejected: A folder for objects that cannot be taken over; None = they are only listed.
  """

  email_domain: str = ''
  admins: bool = False
  passwords: pathlib.Path | None = None
  rejected: pathlib.Path | None = None


@dataclasses.dataclass(slots=True)
class Report:
  """What was done, or would be.

  Attributes:
    counts: Numbers by subject.
    notes: What an administrator should know; nothing is lost.
    warnings: What is not taken over.
    errors: Why nothing can be taken over at all.
  """

  counts: std_collections.Counter[str] = dataclasses.field(default_factory=std_collections.Counter)
  notes: list[str] = dataclasses.field(default_factory=list)
  warnings: list[str] = dataclasses.field(default_factory=list)
  errors: list[str] = dataclasses.field(default_factory=list)

  def text(self) -> str:
    """The report for the terminal.

    Returns:
      The lines.
    """
    lines = [f'{name}: {number}' for name, number in self.counts.items()]
    for title, entries in (('Notes', self.notes), ('Not taken over', self.warnings), ('Errors', self.errors)):
      if entries:
        lines += ['', f'{title}:', *(f'  - {entry}' for entry in entries)]
    return '\n'.join(lines)


def _last_segment(path: str) -> str:
  return path.rstrip('/').rpartition('/')[2]  # DAViCal stores paths decoded


def _some(entries: list[str]) -> str:
  shown = ', '.join(entries[:_MAX_LISTED])
  return f'{shown} and {len(entries) - _MAX_LISTED} more' if len(entries) > _MAX_LISTED else shown


class Conversion:
  """One run. Everything happens in the transaction of the given session; the caller commits it or rolls it back.

  Args:
    session: Session of the horae database.
    database: The DAViCal database.
    source: What was read from it.
    settings: DAV settings of horae.
    options: Choices of the administrator.
  """

  def __init__(self, session: AsyncSession, database: DavicalDatabase, source: Source, settings: DavSettings, options: Options) -> None:
    self.session = session
    self.database = database
    self.source = source
    self.settings = settings
    self.options = options
    self.report = Report()
    self._principals: dict[int, DavPrincipal] = {}
    self._collections: dict[int, Collection] = {}
    self._passwords: list[tuple[str, str, str]] = []
    self._rejected = 0

  async def run(self) -> Report:
    """Create everything.

    Returns:
      The report; with errors nothing was created.
    """
    emails = self._emails()
    await self._check_conflicts(emails)
    if self.report.errors:
      return self.report
    for principal in self.source.principals.values():
      await self._principal(principal, emails.get(principal.id, ''))
    await self._members()
    for collection in self.source.collections.values():
      await self._collection(collection)
    await self._defaults()
    await self._sharing()
    await self._bindings()
    self._left_out()
    self._write_passwords()
    audit.record(self.session, 'davical.import', actor_label='davical import', details=dict(self.report.counts))
    await self.session.flush()
    return self.report

  # --- accounts ---------------------------------------------------------------------------------------------------------

  def _emails(self) -> dict[int, str]:
    found: dict[int, str] = {}
    used: dict[str, str] = {}
    for principal in self.source.principals.values():
      if principal.kind == Kind.GROUP:
        continue
      candidates = [principal.email, principal.username if '@' in principal.username else '']
      if self.options.email_domain:
        candidates.append(f'{slugify(principal.username)}@{self.options.email_domain}')
      for candidate in candidates:
        try:
          email = users.validate_email(candidate)
        except ValueError:
          continue
        if email not in used:
          found[principal.id], used[email] = email, principal.username
          break
      else:
        reason = (
          f'its address {principal.email} belongs to {used[principal.email.lower()]}' if principal.email.lower() in used else 'it has no valid e-mail address'
        )
        self.report.errors.append(f'{principal.username}: {reason}; correct it in DAViCal or use --email-domain')
      if found.get(principal.id, '') not in {'', principal.email.lower()}:
        self.report.notes.append(f'{principal.username} gets the e-mail address {found[principal.id]}')
    return found

  async def _check_conflicts(self, emails: dict[int, str]) -> None:
    taken = set((await self.session.scalars(sa.select(DavPrincipal.email))).all())
    names = set((await self.session.scalars(sa.select(Group.name))).all())
    for principal in self.source.principals.values():
      group_name = principal.name[:_MAX_GROUP_NAME]
      if principal.kind == Kind.GROUP and group_name in names:
        self.report.errors.append(f'there are two groups called {group_name}, or horae already has one')
      elif principal.kind == Kind.GROUP:
        names.add(group_name)
      elif principal.kind != Kind.PERSON and emails.get(principal.id) in taken:
        self.report.errors.append(f'horae already has the address {emails[principal.id]} of {principal.username}')
      elif principal.kind == Kind.PERSON and emails.get(principal.id) in taken and not await self._is_empty(emails[principal.id]):
        self.report.errors.append(f'the account {emails[principal.id]} exists in horae and has calendar entries or contacts already; was this imported before?')

  async def _is_empty(self, email: str) -> bool:
    query = sa.select(Item.id).join(Collection, Collection.id == Item.collection_id).join(DavPrincipal, DavPrincipal.id == Collection.owner_id)
    return await self.session.scalar(query.where(DavPrincipal.email == email).limit(1)) is None

  async def _principal(self, source: SourcePrincipal, email: str) -> None:
    if source.kind == Kind.PERSON:
      row = await self._person(source, email)
    elif source.kind == Kind.GROUP:
      group = await groups.create_group(self.session, name=source.name[:_MAX_GROUP_NAME], description='')
      row = await self.session.scalar(sa.select(DavPrincipal).where(DavPrincipal.group_id == group.id))
      if row is not None:
        await self._keep_name(row, source)
      self.report.counts['groups'] += 1
    else:
      kind = DavPrincipalKind.ROOM if source.kind == Kind.ROOM else DavPrincipalKind.RESOURCE
      row = await principals.create_resource(
        self.session,
        kind=kind,
        name=await free_name(self.session, source.username),
        display_name=source.name[:200],
        description='',
        email=email,
        booking_policy=BookingPolicy.MANUAL,
        calendar=False,
      )
      self.report.counts['rooms and resources'] += 1
    if row is None:
      raise RuntimeError(f'no principal for {source.username}')
    self._principals[source.id] = row

  async def _keep_name(self, row: DavPrincipal, source: SourcePrincipal) -> None:
    if row.name != slugify(source.username):
      row.name = await free_name(self.session, source.username)
      await self.session.flush()
    if row.name != source.username:
      self.report.notes.append(f'{source.username} is called {row.name} in addresses')

  async def _person(self, source: SourcePrincipal, email: str) -> DavPrincipal | None:
    existing = await users.find_user_by_email(self.session, email)
    if existing is not None:
      self.report.notes.append(f'{source.username} is the existing account {email}')
      return await principals.of_user(self.session, existing.id)
    password = secrets.token_urlsafe(18) if self.options.passwords is not None else None
    wanted = BuiltinRole.ADMIN if source.admin and self.options.admins else BuiltinRole.USER
    user: User = await users.create_user(
      self.session,
      None,
      email=email,
      full_name=source.name[:200],
      password=password,
      role_ids=[(await users.builtin_role(self.session, wanted)).id],
      must_change_password=password is not None,
      check_policy=False,
      dav=self.settings.model_copy(update={'default_calendar': '', 'default_addressbook': ''}),
    )
    if password is not None:
      self._passwords.append((source.username, email, password))
    if not source.active:
      user.status = UserStatus.BLOCKED
      self.report.counts['blocked users'] += 1
    row = await principals.of_user(self.session, user.id)
    if row is not None:
      await self._keep_name(row, source)
    self.report.counts['users'] += 1
    return row

  def _groups_of(self, member: int) -> set[int]:
    found: set[int] = set()
    waiting = [member]
    while waiting:
      current = waiting.pop()
      for group, members in self.source.members.items():
        if current in members and group not in found:
          found.add(group)
          waiting.append(group)
    return found

  async def _members(self) -> None:
    # groups contain only people in horae, so the members of a group within a group become members of both
    for person in self._people():
      user_id = self._principals[person].user_id
      for group_id in sorted(self._groups_of(person)):
        target = self.source.principals.get(group_id)
        if target is None or target.kind != Kind.GROUP or user_id is None:
          continue
        group = await self.session.get(Group, self._principals[group_id].group_id)
        if group is not None:
          await groups.add_member(self.session, group, user_id=user_id)
          self.report.counts['group memberships'] += 1

  def _people(self) -> list[int]:
    return [principal.id for principal in self.source.principals.values() if principal.kind == Kind.PERSON]

  # --- calendars and address books --------------------------------------------------------------------------------------

  async def _collection(self, source: SourceCollection) -> None:
    owner = self._principals[source.owner]
    kind = CollectionKind.CALENDAR if source.calendar else CollectionKind.ADDRESSBOOK
    if not source.calendar and not source.addressbook:
      # the inbox and outbox of DAViCal, or a plain folder
      if [item async for item in self.database.items(source)] and not _last_segment(source.path).startswith('.'):
        self.report.warnings.append(f'{source.path} is neither a calendar nor an address book')
      return
    entries = [item async for item in self.database.items(source)]
    name = _last_segment(source.path)
    try:
      collections.check_name(name)
      taken = await collections.name_taken(self.session, owner, kind, name)
    except DavError:
      taken = True  # a name the server cannot hold: the collection gets a random one
    if taken:
      name = str(uuid.uuid4())
      self.report.notes.append(f'{source.path} gets the address name {name}')
    color = source.properties.get(_COLOR, '').strip()
    try:
      color = collections.check_color(color) or ''
    except DavError:
      color = ''
    row = await collections.create(
      self.session,
      owner,
      kind,
      name=name,
      display_name=source.name or name,
      description=source.description or next((source.properties[key] for key in _DESCRIPTIONS if key in source.properties), ''),
      color=color or None,
      components=self._components(source, entries) if source.calendar else (),
      timezone=self._timezone(source.tzid) if source.calendar else None,
      transparent=source.transparent,
    )
    order = source.properties.get(_ORDER, '').strip()
    row.sort_order = int(order) if re.fullmatch(r'\d{1,9}', order) else 0
    self._collections[source.id] = row
    self.report.counts['calendars' if source.calendar else 'address books'] += 1
    await self._items(source, row, entries)

  @staticmethod
  def _components(source: SourceCollection, entries: list[SourceItem]) -> list[str]:
    wanted = [name.upper() for name in re.findall(r'name="([A-Za-z]+)"', source.properties.get(_COMPONENTS, ''))]
    allowed = [name for name in wanted if name in ical.ALL_COMPONENTS] or list(DEFAULT_COMPONENTS)
    present = {item.kind for item in entries if item.kind in ical.ALL_COMPONENTS}
    return [*allowed, *sorted(present.difference(allowed))]

  def _timezone(self, tzid: str) -> str | None:
    name = self.source.timezones.get(tzid, tzid)
    return times.vtimezone(name) if name and times.timezone_by_id(name) is not None else None

  async def _items(self, source: SourceCollection, row: Collection, entries: list[SourceItem]) -> None:
    if not entries:
      return
    seq = await items.lock_collection(self.session, row)
    failures: std_collections.Counter[str] = std_collections.Counter()
    for entry in entries:
      problem = await self._item(row, entry, seq)
      if problem is not None:
        failures[problem] += 1
        self._reject(entry)
    for problem, number in failures.items():
      self.report.warnings.append(f'{source.path}: {number} of {len(entries)} entries: {problem}')

  async def _item(self, row: Collection, entry: SourceItem, seq: int) -> str | None:
    subject = {'VEVENT': 'events', 'VTODO': 'tasks', 'VCARD': 'contacts'}.get(entry.kind, 'other entries')
    exact = ical.with_timezones(entry.data) if row.kind == CollectionKind.CALENDAR else entry.data
    problem = await self._store(row, entry, _last_segment(entry.path), exact, seq)
    if problem is None:
      self.report.counts[subject] += 1
      return None
    # old clients left out what the standards demand (UID, DTSTAMP), or put several events into one object
    try:
      parts = transfer.split(row.kind, entry.data)
    except DavError:
      return problem
    if [part.data for part in parts] == [exact]:
      return problem
    for number, part in enumerate(parts):
      name = _last_segment(entry.path) if number == 0 else f'{uuid.uuid4()}{pathlib.PurePath(entry.path).suffix}'
      if await self._store(row, entry, name, part.data, seq) is not None:
        return problem
      self.report.counts[subject] += 1
    self.report.counts['of these repaired'] += len(parts)
    return None

  async def _store(self, row: Collection, entry: SourceItem, name: str, data: str, seq: int) -> str | None:
    try:
      async with self.session.begin_nested():
        item = await items.store(self.session, row, name, data, seq=seq, settings=self.settings, existing=None)
        await self._adopt(row, item)
        item.updated_at = entry.modified or item.updated_at
    except DavError as exc:
      return exc.message
    self.session.expunge(item)  # large calendars need not stay in memory
    return None

  def _reject(self, entry: SourceItem) -> None:
    self._rejected += 1
    self.report.counts['rejected entries'] = self._rejected
    if self.options.rejected is None:
      return
    self.options.rejected.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = self.options.rejected / f'{self._rejected:05}-{slugify(entry.path)[-80:]}'
    with _private_file(target) as output:
      output.write(entry.data)

  async def _adopt(self, calendar: Collection, item: Item) -> None:
    # meetings take part in scheduling from now on; nobody gets a message
    owner = calendar.owner
    if calendar.kind != CollectionKind.CALENDAR or owner.email is None or 'ORGANIZER' not in item.data:
      return
    if itip.role_of(ical.parse_tree(item.data), f'mailto:{owner.email}') == itip.Role.NONE:
      return
    others = sa.select(Item.id).join(Collection, Collection.id == Item.collection_id)
    others = others.where(Collection.owner_id == owner.id, Collection.kind == CollectionKind.CALENDAR, Item.uid == item.uid, Item.id != item.id)
    if await self.session.scalar(others.where(Item.schedule_tag.is_not(None)).limit(1)) is None:
      item.schedule_tag = scheduling.new_tag()
      await self.session.flush()

  async def _defaults(self) -> None:
    by_path = {source.path: self._collections[source.id] for source in self.source.collections.values() if source.id in self._collections}
    for source in self.source.principals.values():
      row = self._principals[source.id]
      own = [(path, item) for path, item in by_path.items() if item.owner_id == row.id and 'VEVENT' in item.components]
      chosen = [item for path, item in own if source.default_calendar and path in urllib.parse.unquote(source.default_calendar)]
      if source.kind == Kind.GROUP:  # gets no invitations
        continue
      if own:  # else the oldest one
        row.default_calendar_id = (chosen or [item for _, item in own])[0].id
      for kind, name in ((CollectionKind.CALENDAR, self.settings.default_calendar), (CollectionKind.ADDRESSBOOK, self.settings.default_addressbook)):
        needed = kind == CollectionKind.CALENDAR or source.kind == Kind.PERSON
        if needed and name and not await collections.owned(self.session, row, kind):
          await collections.create(self.session, row, kind, name=principals.DEFAULT_COLLECTION, display_name=name)
    await self.session.flush()

  # --- sharing ----------------------------------------------------------------------------------------------------------

  async def _sharing(self) -> None:
    identities = {person: frozenset({person, *self._groups_of(person)}) for person in self._people()}
    receivers = {item.id for item in self.source.principals.values() if item.kind in {Kind.PERSON, Kind.GROUP}}
    expanded: list[str] = []
    separate: list[str] = []
    for owner in self.source.principals.values():
      rules = Rules({key: mask for key, mask in owner.grants.items() if key in receivers and key != owner.id}, owner.default)
      own = [item for item in self.source.collections.values() if item.owner == owner.id and item.id in self._collections]
      if owner.kind == Kind.GROUP and own:
        # horae lets members write what their group owns; in DAViCal that needed a grant
        await self.session.execute(sa.delete(Grant).where(Grant.owner_id == self._principals[owner.id].id))
      if not any(item.grants or item.default is not None for item in own):
        await self._grant(self._principals[owner.id], rules.default or Privilege.NONE, dict(rules.grants))
        continue
      # who may act for the owner in scheduling keeps that for all calendars
      scheduling_only = {key: Privilege.SCHEDULE_SEND for key, mask in rules.grants.items() if mask & Privilege.SCHEDULE_SEND == Privilege.SCHEDULE_SEND}
      await self._grant(self._principals[owner.id], Privilege.NONE, scheduling_only)
      if any(rules.grants.values()) or bool(rules.default):
        separate.append(owner.username)
      rules = Rules({key: on_content(mask) for key, mask in rules.grants.items()}, on_content(rules.default or Privilege.NONE))
      others = {person: found for person, found in identities.items() if person != owner.id}
      for item in own:
        grants = translate(_content_rules(item, receivers), rules, others)
        if grants.person_by_person:
          expanded.append(item.path)
        await self._grant(self._collections[item.id], grants.everyone, grants.principals)
    if separate:
      self.report.notes.append(f'shared calendar by calendar, so new calendars of these owners are not shared by themselves: {_some(separate)}')
    if expanded:
      self.report.notes.append(f'shared person by person, because DAViCal gave some members of a group less than the group: {_some(expanded)}')

  async def _grant(self, scope: Collection | DavPrincipal, everyone: Privilege, grants: dict[int, Privilege]) -> None:
    if everyone:
      present = next((row.mask for row in await collections.grants_on(self.session, scope) if row.grantee_kind == GranteeKind.AUTHENTICATED), Privilege.NONE)
      await collections.set_grant(self.session, scope, GranteeKind.AUTHENTICATED, None, everyone | present)
      self.report.counts['grants'] += 1
    for key, mask in grants.items():
      if mask:
        await collections.set_grant(self.session, scope, GranteeKind.PRINCIPAL, self._principals[key], mask)
        self.report.counts['grants'] += 1

  async def _bindings(self) -> None:
    external = 0
    for binding in self.source.bindings:
      principal = self._principals.get(binding.principal)
      if binding.collection is None:
        external += 1
        continue
      row = self._collections.get(binding.collection)
      if principal is None or row is None or row.owner_id == principal.id or principal.kind not in {DavPrincipalKind.INDIVIDUAL, DavPrincipalKind.GROUP}:
        continue
      if binding.ticket is not None and (mask := on_content(binding.ticket)):
        grants = await collections.grants_on(self.session, row)
        present = next((grant.mask for grant in grants if grant.grantee_id == principal.id), Privilege.NONE)
        await collections.set_grant(self.session, row, GranteeKind.PRINCIPAL, principal, present | mask)
      name: str | None = _last_segment(binding.path) or None
      if name is not None:
        try:
          collections.check_name(name)
        except DavError:
          name = None  # a name the server cannot hold: the binding gets the generated one
        if name is not None and await collections.name_taken(self.session, principal, row.kind, name):
          name = None
      bound = await collections.bind(self.session, principal, row, name)
      if binding.name and binding.name != row.display_name:
        bound.display_name = binding.name[:200]
      self.report.counts['shared collections shown in homes'] += 1
    for row in self._collections.values():
      await groups.show_to_members(self.session, row, self.settings)  # those who may read it
    if external:
      self.report.warnings.append(f'{external} subscriptions to calendars on other servers')

  # --- the rest ---------------------------------------------------------------------------------------------------------

  def _left_out(self) -> None:
    public = [item.path for item in self.source.collections.values() if item.public and item.id in self._collections]
    if public:
      self.report.warnings.append(f'access without an account to {_some(public)}')
    if self.source.tickets:
      self.report.warnings.append(f'{self.source.tickets} tickets (access without an account)')
    admins = [item.username for item in self.source.principals.values() if item.admin and item.kind == Kind.PERSON]
    if admins and not self.options.admins:
      self.report.notes.append(f'administrators of DAViCal become ordinary users (--admins to keep them): {_some(admins)}')
    if self.options.passwords is None:
      self.report.notes.append('new accounts have no password: users come in by single sign-on, or use --passwords for one-time passwords')

  def _write_passwords(self) -> None:
    if self.options.passwords is None:
      return
    with _private_file(self.options.passwords) as output:
      writer = csv.writer(output)
      writer.writerow(('username', 'email', 'one-time password'))
      writer.writerows(self._passwords)


def _content_rules(collection: SourceCollection, receivers: set[int]) -> Rules:
  default = on_content(collection.default) if collection.default is not None else None
  return Rules({key: on_content(mask) for key, mask in collection.grants.items() if key in receivers}, default)


def _private_file(path: pathlib.Path) -> io.TextIOWrapper:
  return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w', encoding='utf-8', newline='')
