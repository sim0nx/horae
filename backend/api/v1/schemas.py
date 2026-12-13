"""Request/response models of the v1 API shared by several routers."""

import datetime as dt
import re
import uuid
from typing import Annotated, Any

import pydantic

from backend.auth.permissions import GlobalPermission
from backend.db.models import Role, User, UserStatus
from backend.services import users as user_service

Name = Annotated[str, pydantic.StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Identifier = Annotated[str, pydantic.StringConstraints(strip_whitespace=True, pattern=r'^[a-z0-9][a-z0-9._-]{0,63}$')]
Description = Annotated[str, pydantic.StringConstraints(strip_whitespace=True, max_length=500)]
# the policy (16+ chars, classes) is enforced by the service; this only bounds the input size
Password = Annotated[str, pydantic.StringConstraints(min_length=1, max_length=1024)]
# the same rule as the CLI and OIDC provisioning (special-use domains such as .test are allowed)
Email = Annotated[str, pydantic.StringConstraints(max_length=320), pydantic.AfterValidator(user_service.validate_email)]


_FORBIDDEN = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\ufffe\uffff]')


def _check_text(value: Any) -> None:
  if isinstance(value, str) and _FORBIDDEN.search(value):
    raise ValueError('control characters are not allowed')
  for item in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
    _check_text(item)


class Strict(pydantic.BaseModel):
  """Request bodies reject unknown fields, and characters that neither XML nor the database can hold.

  Attributes:
    model_config: Unknown fields are an error.
  """

  model_config = pydantic.ConfigDict(extra='forbid')

  @pydantic.model_validator(mode='before')
  @classmethod
  def _no_control_characters(cls, data: Any) -> Any:
    _check_text(data)
    return data


class RoleRef(pydantic.BaseModel):
  """Short role reference inside a user.

  Attributes:
    id: The role.
    name: Its name.
  """

  id: uuid.UUID
  name: str


class UserOut(pydantic.BaseModel):
  """A user as returned by the API (never includes secrets).

  Attributes:
    id: The user.
    email: E-mail address (login name).
    full_name: Display name.
    status: Active or blocked.
    allow_password: Password logins allowed.
    allow_oidc: OIDC logins allowed.
    otp_required: Password logins need a second factor.
    must_change_password: The password is a one-time password.
    has_password: A password is set.
    roles: Assigned roles.
    permissions: Effective global permissions.
    created_at: When the user was created.
    last_seen_at: Last request.
  """

  id: uuid.UUID
  email: str
  full_name: str
  status: UserStatus
  allow_password: bool
  allow_oidc: bool
  otp_required: bool
  must_change_password: bool
  has_password: bool
  roles: list[RoleRef]
  permissions: list[GlobalPermission]
  created_at: dt.datetime
  last_seen_at: dt.datetime | None

  @classmethod
  def of(cls, user: User) -> 'UserOut':
    """Build from a model.

    Args:
      user: The user.

    Returns:
      The API representation.
    """
    return cls(
      id=user.id,
      email=user.email,
      full_name=user.full_name,
      status=user.status,
      allow_password=user.allow_password,
      allow_oidc=user.allow_oidc,
      otp_required=user.otp_required,
      must_change_password=user.must_change_password,
      has_password=user.password_hash is not None,
      roles=sorted((RoleRef(id=role.id, name=role.name) for role in user.roles), key=lambda ref: ref.name),
      permissions=sorted(user_service.effective_permissions(user)),
      created_at=user.created_at,
      last_seen_at=user.last_seen_at,
    )


class UserCreate(Strict):
  """Create a user; without a password the user can only log in via OIDC.

  Attributes:
    email: E-mail address (login name).
    full_name: Display name.
    password: Initial password.
    must_change_password: The initial password is a one-time password.
    role_ids: Roles to assign.
    allow_password: Password logins allowed.
    allow_oidc: OIDC logins allowed.
    otp_required: Password logins need a second factor.
  """

  email: Email
  full_name: Name
  password: Password | None = None
  must_change_password: bool = True
  role_ids: list[uuid.UUID] = []
  allow_password: bool = True
  allow_oidc: bool = True
  otp_required: bool = False


class UserUpdate(Strict):
  """Partial update; omitted fields stay unchanged.

  Attributes:
    email: E-mail address (login name).
    full_name: Display name.
    role_ids: Manual role assignments.
    allow_password: Password logins allowed.
    allow_oidc: OIDC logins allowed.
    otp_required: Password logins need a second factor.
  """

  email: Email | None = None
  full_name: Name | None = None
  role_ids: list[uuid.UUID] | None = None
  allow_password: bool | None = None
  allow_oidc: bool | None = None
  otp_required: bool | None = None


class PasswordSet(Strict):
  """Admin password reset.

  Attributes:
    password: The new password.
    must_change: The user must choose a new one at the next login.
    revoke_api_keys: Also revoke all app passwords of the user, for an account that was taken over.
  """

  password: Password
  must_change: bool = True
  revoke_api_keys: bool = False


class UserList(pydantic.BaseModel):
  """A page of users.

  Attributes:
    items: The users of this page.
    total: Number of matching users.
  """

  items: list[UserOut]
  total: int


class RoleOut(pydantic.BaseModel):
  """A role.

  Attributes:
    id: The role.
    name: Unique name.
    description: What it is for.
    builtin: Created by the migrations (cannot be deleted or renamed).
    permissions: Its global permissions.
  """

  id: uuid.UUID
  name: str
  description: str
  builtin: bool
  permissions: list[GlobalPermission]

  @classmethod
  def of(cls, role: Role) -> 'RoleOut':
    """Build from a model.

    Args:
      role: The role.

    Returns:
      The API representation.
    """
    return cls(id=role.id, name=role.name, description=role.description, builtin=role.builtin, permissions=sorted(role.permissions))


class RoleCreate(Strict):
  """Create a custom role.

  Attributes:
    name: Unique name.
    description: What it is for.
    permissions: Its global permissions.
  """

  name: Identifier
  description: Description = ''
  permissions: set[GlobalPermission] = set()


class RoleUpdate(Strict):
  """Partial update of a role.

  Attributes:
    name: New name.
    description: New description.
    permissions: New permissions.
  """

  name: Identifier | None = None
  description: Description | None = None
  permissions: set[GlobalPermission] | None = None


class PermissionCatalog(pydantic.BaseModel):
  """All permissions known to the server.

  Attributes:
    global_permissions: Permissions granted through roles.
  """

  global_permissions: list[GlobalPermission]
