"""Admin security settings: global MFA enforcement."""

from typing import Annotated

import fastapi
import pydantic

from backend.api.v1.schemas import Strict
from backend.auth import mfa
from backend.auth.permissions import GlobalPermission
from backend.auth.principal import Principal, require
from backend.db.engine import DbSession

router = fastapi.APIRouter(prefix='/settings', tags=['settings'])

Admin = Annotated[Principal, fastapi.Depends(require(GlobalPermission.ADMIN))]


class SecuritySettingsOut(pydantic.BaseModel):
  """Security settings editable in the UI.

  Attributes:
    require_mfa: Every password login needs a second factor.
  """

  require_mfa: bool


class SecuritySettingsIn(Strict):
  """Change security settings.

  Attributes:
    require_mfa: Every password login needs a second factor.
  """

  require_mfa: bool


@router.get('/security')
async def get_security_settings(session: DbSession, _admin: Admin) -> SecuritySettingsOut:
  """Current security settings.

  Args:
    session: The database session.
    _admin: An admin.

  Returns:
    The settings.
  """
  return SecuritySettingsOut(require_mfa=await mfa.global_mfa_required(session))


@router.put('/security')
async def set_security_settings(body: SecuritySettingsIn, session: DbSession, _admin: Admin) -> SecuritySettingsOut:
  """Require a second factor for every password login (users without one must enrol at their next login).

  Args:
    body: The new settings.
    session: The database session.
    _admin: An admin.

  Returns:
    The settings.
  """
  await mfa.set_global_mfa_required(session, required=body.require_mfa)
  return SecuritySettingsOut(require_mfa=body.require_mfa)
