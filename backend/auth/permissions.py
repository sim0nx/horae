"""Permission model of the web API: global permissions granted via roles.

Access to calendars and address books is not a global permission: it comes from ownership and WebDAV grants
(`backend.dav.privileges`).
"""

import enum


class GlobalPermission(enum.StrEnum):
  """Permissions granted through roles.

  Attributes:
    ADMIN: Implies every other permission.
    USER_MANAGE: Users, roles, groups, service accounts.
    RESOURCE_MANAGE: Rooms and resources (principals without a login).
    COLLECTION_MANAGE: Every calendar and address book: properties, grants, deletion (not their content).
    AUDIT_READ: Read the audit log.
  """

  ADMIN = 'admin'
  USER_MANAGE = 'user.manage'
  RESOURCE_MANAGE = 'resource.manage'
  COLLECTION_MANAGE = 'collection.manage'
  AUDIT_READ = 'audit.read'


ALL_GLOBAL_PERMISSIONS = frozenset(GlobalPermission)


def expand(permissions: frozenset[GlobalPermission] | set[GlobalPermission]) -> frozenset[GlobalPermission]:
  """Effective permissions: `admin` implies all global permissions.

  Args:
    permissions: Permissions as granted.

  Returns:
    The effective permissions.
  """
  if GlobalPermission.ADMIN in permissions:
    return ALL_GLOBAL_PERMISSIONS
  return frozenset(permissions)


class BuiltinRole(enum.StrEnum):
  """Roles created by the migrations; they cannot be deleted or renamed.

  Attributes:
    ADMIN: Every permission.
    RESOURCE_MANAGER: Manages rooms and resources.
    USER: No global permissions (own and shared collections only).
  """

  ADMIN = 'admin'
  RESOURCE_MANAGER = 'resource-manager'
  USER = 'user'


BUILTIN_ROLE_PERMISSIONS: dict[BuiltinRole, frozenset[GlobalPermission]] = {
  BuiltinRole.ADMIN: frozenset({GlobalPermission.ADMIN}),
  BuiltinRole.RESOURCE_MANAGER: frozenset({GlobalPermission.RESOURCE_MANAGE}),
  BuiltinRole.USER: frozenset(),
}
BUILTIN_ROLE_DESCRIPTIONS: dict[BuiltinRole, str] = {
  BuiltinRole.ADMIN: 'Everything',
  BuiltinRole.RESOURCE_MANAGER: 'Manage rooms and resources',
  BuiltinRole.USER: 'Own calendars and address books, and those shared with the user',
}
