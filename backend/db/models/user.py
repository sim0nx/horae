"""Users, roles, role assignments and groups."""

import datetime as dt
import enum
import uuid

import sqlalchemy as sa
from sqlalchemy import orm

from backend.auth.permissions import GlobalPermission
from backend.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, enum_column, utcnow


class UserStatus(enum.StrEnum):
  """Whether a user may authenticate.

  Attributes:
    ACTIVE: May log in and use API keys.
    BLOCKED: Cannot authenticate (new OIDC accounts wait here unless auto-activated).
  """

  ACTIVE = 'active'
  BLOCKED = 'blocked'


class RoleSource(enum.StrEnum):
  """Where a role assignment comes from; OIDC logins re-sync only `oidc` assignments.

  Attributes:
    MANUAL: Assigned by an admin.
    OIDC: Derived from the roles claim at the last OIDC login.
  """

  MANUAL = 'manual'
  OIDC = 'oidc'


class User(UUIDPrimaryKeyMixin, TimestampMixin, Base):
  """A person who can log in (password and/or OIDC).

  Attributes:
    email: Login name, normalised to lower case.
    full_name: Display name.
    password_hash: argon2id hash; None for OIDC-only accounts.
    status: Whether the user may log in.
    allow_password: Password logins are allowed.
    allow_oidc: Single sign-on is allowed.
    otp_required: Password logins need a second factor.
    must_change_password: An admin-set one-time password must be changed first.
    password_changed_at: When the password was last set.
    last_seen_at: Last authenticated request.
    role_assignments: Roles of the user.
  """

  __tablename__ = 'user'

  email: orm.Mapped[str] = orm.mapped_column(sa.String(320), unique=True)
  full_name: orm.Mapped[str] = orm.mapped_column(sa.String(200))
  password_hash: orm.Mapped[str | None] = orm.mapped_column(sa.String(255))
  status: orm.Mapped[UserStatus] = orm.mapped_column(enum_column(UserStatus, 'user_status'), default=UserStatus.ACTIVE)
  allow_password: orm.Mapped[bool] = orm.mapped_column(default=True)
  allow_oidc: orm.Mapped[bool] = orm.mapped_column(default=True)
  otp_required: orm.Mapped[bool] = orm.mapped_column(default=False)
  must_change_password: orm.Mapped[bool] = orm.mapped_column(default=False)
  password_changed_at: orm.Mapped[dt.datetime | None]
  last_seen_at: orm.Mapped[dt.datetime | None]

  role_assignments: orm.Mapped[list['UserRole']] = orm.relationship(back_populates='user', cascade='all, delete-orphan', lazy='selectin')

  @property
  def roles(self) -> list['Role']:
    """Assigned roles (any source).

    Returns:
      The roles.
    """
    return [assignment.role for assignment in self.role_assignments]

  @property
  def global_permissions(self) -> frozenset[GlobalPermission]:
    """Union of the permissions of all assigned roles (not expanded).

    Returns:
      The permissions.
    """
    return frozenset(permission for role in self.roles for permission in role.permissions)


class Role(UUIDPrimaryKeyMixin, TimestampMixin, Base):
  """A named set of global permissions.

  Attributes:
    name: Unique name.
    description: What the role is for.
    builtin: Created by the migrations; cannot be renamed, changed or deleted.
    permission_rows: The role's permissions.
  """

  __tablename__ = 'role'

  name: orm.Mapped[str] = orm.mapped_column(sa.String(64), unique=True)
  description: orm.Mapped[str] = orm.mapped_column(sa.String(500), default='')
  builtin: orm.Mapped[bool] = orm.mapped_column(default=False)

  permission_rows: orm.Mapped[list['RolePermission']] = orm.relationship(back_populates='role', cascade='all, delete-orphan', lazy='selectin')

  @property
  def permissions(self) -> frozenset[GlobalPermission]:
    """Permissions granted by this role.

    Returns:
      The permissions.
    """
    return frozenset(row.permission for row in self.permission_rows)

  def set_permissions(self, permissions: set[GlobalPermission] | frozenset[GlobalPermission]) -> None:
    """Replace the role's permissions.

    Args:
      permissions: The new permissions.
    """
    current = {row.permission: row for row in self.permission_rows}
    for permission, row in current.items():
      if permission not in permissions:
        self.permission_rows.remove(row)
    for permission in permissions:
      if permission not in current:
        self.permission_rows.append(RolePermission(permission=permission))


class RolePermission(Base):
  """One permission of a role.

  Attributes:
    role_id: The role.
    permission: The permission.
    role: The role.
  """

  __tablename__ = 'role_permission'

  role_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('role.id', ondelete='CASCADE'), primary_key=True)
  permission: orm.Mapped[GlobalPermission] = orm.mapped_column(enum_column(GlobalPermission, 'global_permission'), primary_key=True)

  role: orm.Mapped[Role] = orm.relationship(back_populates='permission_rows')


class UserRole(Base):
  """Assignment of a role to a user.

  Attributes:
    user_id: The user.
    role_id: The role.
    source: Manual or from the OIDC role mapping.
    user: The user.
    role: The role.
  """

  __tablename__ = 'user_role'

  user_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('user.id', ondelete='CASCADE'), primary_key=True)
  role_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('role.id', ondelete='CASCADE'), primary_key=True, index=True)
  source: orm.Mapped[RoleSource] = orm.mapped_column(enum_column(RoleSource, 'role_source'), default=RoleSource.MANUAL)

  user: orm.Mapped[User] = orm.relationship(back_populates='role_assignments')
  role: orm.Mapped[Role] = orm.relationship(lazy='selectin')


class Group(UUIDPrimaryKeyMixin, TimestampMixin, Base):
  """A named set of users and service accounts, which collections can be shared with; managed by `user.manage`.

  Attributes:
    name: Unique name.
    description: What the group is for.
    members: The members.
  """

  __tablename__ = 'user_group'

  name: orm.Mapped[str] = orm.mapped_column(sa.String(64), unique=True)
  description: orm.Mapped[str] = orm.mapped_column(sa.String(500), default='')

  members: orm.Mapped[list['GroupMember']] = orm.relationship(back_populates='group', cascade='all, delete-orphan', lazy='selectin')


class GroupMember(UUIDPrimaryKeyMixin, Base):
  """Membership of a user or a service account (exactly one) in a group.

  Attributes:
    group_id: The group.
    user_id: The member, if a user.
    service_account_id: The member, if a service account.
    created_at: When the member was added.
    group: The group.
  """

  __tablename__ = 'group_member'
  __table_args__ = (
    sa.CheckConstraint('(user_id IS NULL) != (service_account_id IS NULL)', name='exactly_one_member'),
    sa.UniqueConstraint('group_id', 'user_id'),
    sa.UniqueConstraint('group_id', 'service_account_id'),
  )

  group_id: orm.Mapped[uuid.UUID] = orm.mapped_column(sa.ForeignKey('user_group.id', ondelete='CASCADE'))
  user_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(sa.ForeignKey('user.id', ondelete='CASCADE'), index=True)
  service_account_id: orm.Mapped[uuid.UUID | None] = orm.mapped_column(sa.ForeignKey('service_account.id', ondelete='CASCADE'), index=True)
  created_at: orm.Mapped[dt.datetime] = orm.mapped_column(default=utcnow)

  group: orm.Mapped[Group] = orm.relationship(back_populates='members')
