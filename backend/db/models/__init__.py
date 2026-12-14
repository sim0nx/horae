"""All models; importing this package registers every table on `Base.metadata` (Alembic autogenerate relies on it)."""

from backend.db.models.api import ApiKey, ServiceAccount, ServiceAccountRole, ServiceAccountStatus
from backend.db.models.audit import AuditEvent, DavActivity
from backend.db.models.auth import AuthMethod, LoginThrottle, RecoveryCode, SessionState, TotpCredential, UserSession, WebAuthnCredential
from backend.db.models.dav import (
  Binding,
  BookingPolicy,
  Collection,
  CollectionKind,
  DavPrincipal,
  DavPrincipalKind,
  DeadProperty,
  FreeBusyLink,
  Grant,
  GranteeKind,
  Item,
  Lock,
  MessageCount,
  OutsideHours,
  Tombstone,
)
from backend.db.models.mail import MailOutbox
from backend.db.models.oidc import LinkedVia, OidcIdentity, OidcLoginState, OidcPurpose, OidcRoleMapping
from backend.db.models.setting import Setting
from backend.db.models.user import Group, GroupMember, Role, RolePermission, RoleSource, User, UserRole, UserStatus

__all__ = [
  'ApiKey',
  'AuditEvent',
  'AuthMethod',
  'Binding',
  'BookingPolicy',
  'Collection',
  'CollectionKind',
  'DavActivity',
  'DavPrincipal',
  'DavPrincipalKind',
  'DeadProperty',
  'FreeBusyLink',
  'Grant',
  'GranteeKind',
  'Group',
  'GroupMember',
  'Item',
  'LinkedVia',
  'Lock',
  'LoginThrottle',
  'MailOutbox',
  'MessageCount',
  'OidcIdentity',
  'OidcLoginState',
  'OidcPurpose',
  'OidcRoleMapping',
  'OutsideHours',
  'RecoveryCode',
  'Role',
  'RolePermission',
  'RoleSource',
  'ServiceAccount',
  'ServiceAccountRole',
  'ServiceAccountStatus',
  'SessionState',
  'Setting',
  'Tombstone',
  'TotpCredential',
  'User',
  'UserRole',
  'UserSession',
  'UserStatus',
  'WebAuthnCredential',
]
