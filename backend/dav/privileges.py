"""WebDAV privileges (RFC 3744 §3) with the CalDAV (RFC 4791 §6.1) and scheduling (RFC 6638 §6) privileges.

Grants store a bit mask of the atomic privileges; aggregates such as `DAV:write` are derived from it.
"""

import enum
from typing import NamedTuple

DAV_NS = 'DAV:'
CALDAV_NS = 'urn:ietf:params:xml:ns:caldav'


class Privilege(enum.IntFlag):
  """Atomic privileges and their standard aggregates.

  Attributes:
    NONE: Nothing.
    READ_CONTENT: The part of `DAV:read` that is not free/busy: content and properties.
    READ_FREE_BUSY: `CALDAV:read-free-busy`; contained in `DAV:read`.
    WRITE_PROPERTIES: `DAV:write-properties`.
    WRITE_CONTENT: `DAV:write-content`.
    BIND: `DAV:bind`: add members.
    UNBIND: `DAV:unbind`: remove members.
    UNLOCK: `DAV:unlock`: remove locks of others.
    READ_ACL: `DAV:read-acl`.
    READ_PRIVILEGES: `DAV:read-current-user-privilege-set`.
    WRITE_ACL: `DAV:write-acl`: change grants (sharing).
    DELIVER_INVITE: `CALDAV:schedule-deliver-invite` (on the inbox).
    DELIVER_REPLY: `CALDAV:schedule-deliver-reply` (on the inbox).
    QUERY_FREEBUSY: `CALDAV:schedule-query-freebusy` (on the inbox).
    SEND_INVITE: `CALDAV:schedule-send-invite` (on the outbox).
    SEND_REPLY: `CALDAV:schedule-send-reply` (on the outbox).
    SEND_FREEBUSY: `CALDAV:schedule-send-freebusy` (on the outbox).
    READ: `DAV:read`.
    WRITE: `DAV:write`.
    SCHEDULE_DELIVER: `CALDAV:schedule-deliver`.
    SCHEDULE_SEND: `CALDAV:schedule-send`.
    ALL: `DAV:all`.
  """

  NONE = 0
  READ_CONTENT = 1 << 0
  READ_FREE_BUSY = 1 << 1
  WRITE_PROPERTIES = 1 << 2
  WRITE_CONTENT = 1 << 3
  BIND = 1 << 4
  UNBIND = 1 << 5
  UNLOCK = 1 << 6
  READ_ACL = 1 << 7
  READ_PRIVILEGES = 1 << 8
  WRITE_ACL = 1 << 9
  DELIVER_INVITE = 1 << 10
  DELIVER_REPLY = 1 << 11
  QUERY_FREEBUSY = 1 << 12
  SEND_INVITE = 1 << 13
  SEND_REPLY = 1 << 14
  SEND_FREEBUSY = 1 << 15

  READ = READ_CONTENT | READ_FREE_BUSY
  WRITE = WRITE_PROPERTIES | WRITE_CONTENT | BIND | UNBIND
  SCHEDULE_DELIVER = DELIVER_INVITE | DELIVER_REPLY | QUERY_FREEBUSY
  SCHEDULE_SEND = SEND_INVITE | SEND_REPLY | SEND_FREEBUSY
  ALL = READ | WRITE | UNLOCK | READ_ACL | READ_PRIVILEGES | WRITE_ACL | SCHEDULE_DELIVER | SCHEDULE_SEND


# what a read-only credential keeps of the privileges of its owner
READ_ONLY = Privilege.READ | Privilege.READ_ACL | Privilege.READ_PRIVILEGES


class PrivilegeNode(NamedTuple):
  """A node of the `DAV:supported-privilege-set` tree.

  Attributes:
    tag: Clark name of the privilege.
    mask: The atomic privileges it contains.
    description: Human-readable description.
    children: Contained privileges.
  """

  tag: str
  mask: Privilege
  description: str
  children: tuple['PrivilegeNode', ...] = ()


def _dav(name: str) -> str:
  return f'{{{DAV_NS}}}{name}'


def _cal(name: str) -> str:
  return f'{{{CALDAV_NS}}}{name}'


PRIVILEGE_TREE = PrivilegeNode(
  _dav('all'),
  Privilege.ALL,
  'Any operation',
  (
    PrivilegeNode(
      _dav('read'),
      Privilege.READ,
      'Read content and properties',
      (PrivilegeNode(_cal('read-free-busy'), Privilege.READ_FREE_BUSY, 'Read free/busy information'),),
    ),
    PrivilegeNode(
      _dav('write'),
      Privilege.WRITE,
      'Write any object',
      (
        PrivilegeNode(_dav('write-properties'), Privilege.WRITE_PROPERTIES, 'Write properties'),
        PrivilegeNode(_dav('write-content'), Privilege.WRITE_CONTENT, 'Write resource content'),
        PrivilegeNode(_dav('bind'), Privilege.BIND, 'Add members to a collection'),
        PrivilegeNode(_dav('unbind'), Privilege.UNBIND, 'Remove members from a collection'),
      ),
    ),
    PrivilegeNode(_dav('unlock'), Privilege.UNLOCK, 'Remove locks of other principals'),
    PrivilegeNode(_dav('read-acl'), Privilege.READ_ACL, 'Read the access control list'),
    PrivilegeNode(_dav('read-current-user-privilege-set'), Privilege.READ_PRIVILEGES, 'Read the own privileges'),
    PrivilegeNode(_dav('write-acl'), Privilege.WRITE_ACL, 'Change the access control list'),
    PrivilegeNode(
      _cal('schedule-deliver'),
      Privilege.SCHEDULE_DELIVER,
      'Deliver scheduling messages',
      (
        PrivilegeNode(_cal('schedule-deliver-invite'), Privilege.DELIVER_INVITE, 'Deliver invitations'),
        PrivilegeNode(_cal('schedule-deliver-reply'), Privilege.DELIVER_REPLY, 'Deliver replies'),
        PrivilegeNode(_cal('schedule-query-freebusy'), Privilege.QUERY_FREEBUSY, 'Query free/busy time'),
      ),
    ),
    PrivilegeNode(
      _cal('schedule-send'),
      Privilege.SCHEDULE_SEND,
      'Send scheduling messages',
      (
        PrivilegeNode(_cal('schedule-send-invite'), Privilege.SEND_INVITE, 'Send invitations'),
        PrivilegeNode(_cal('schedule-send-reply'), Privilege.SEND_REPLY, 'Send replies'),
        PrivilegeNode(_cal('schedule-send-freebusy'), Privilege.SEND_FREEBUSY, 'Query the free/busy time of others'),
      ),
    ),
  ),
)


def _flatten(node: PrivilegeNode) -> list[PrivilegeNode]:
  return [node, *(item for child in node.children for item in _flatten(child))]


ALL_NODES = tuple(_flatten(PRIVILEGE_TREE))
BY_TAG = {node.tag: node.mask for node in ALL_NODES}


def tags_of(mask: Privilege) -> list[str]:
  """Clark names of every privilege (aggregates included) fully contained in a mask.

  Args:
    mask: Held privileges.

  Returns:
    The names, as `DAV:current-user-privilege-set` lists them.
  """
  return [node.tag for node in ALL_NODES if node.mask & mask == node.mask]


def minimal_tags_of(mask: Privilege) -> list[str]:
  """Clark names covering a mask without listing the parts of a contained aggregate (for `DAV:acl`).

  Args:
    mask: Granted privileges.

  Returns:
    The names.
  """

  def visit(node: PrivilegeNode) -> list[str]:
    if node.mask & mask == node.mask:
      return [node.tag]
    return [tag for child in node.children for tag in visit(child)]

  return visit(PRIVILEGE_TREE)


class AccessLevel(enum.StrEnum):
  """The sharing levels of the web UI, each a fixed set of privileges.

  Attributes:
    FREE_BUSY: Only when the owner is busy.
    READ: Read everything.
    WRITE: Read and change entries, including meetings on behalf of the owner.
    MANAGE: Also rename the collection and change who it is shared with.
    CUSTOM: A combination set by a DAV client that matches none of the levels.
  """

  FREE_BUSY = 'free-busy'
  READ = 'read'
  WRITE = 'write'
  MANAGE = 'manage'
  CUSTOM = 'custom'


LEVEL_PRIVILEGES: dict[AccessLevel, Privilege] = {
  AccessLevel.FREE_BUSY: Privilege.READ_FREE_BUSY | Privilege.QUERY_FREEBUSY,
  AccessLevel.READ: Privilege.READ | Privilege.READ_PRIVILEGES | Privilege.QUERY_FREEBUSY,
  # includes sending: whoever edits a shared calendar also edits its meetings, on behalf of the owner
  AccessLevel.WRITE: Privilege.READ | Privilege.READ_PRIVILEGES | Privilege.QUERY_FREEBUSY | Privilege.WRITE | Privilege.SEND_INVITE | Privilege.SEND_REPLY,
  AccessLevel.MANAGE: Privilege.ALL,
}


def level_of(mask: Privilege) -> AccessLevel:
  """The sharing level of a set of privileges.

  Args:
    mask: Granted privileges.

  Returns:
    The level, `custom` if none matches exactly.
  """
  return next((level for level, privileges in LEVEL_PRIVILEGES.items() if privileges == mask), AccessLevel.CUSTOM)
