"""Version 1 of the JSON API, mounted under `/api/v1`."""

import fastapi

from backend.api.v1 import (
  api_keys,
  audit_log,
  auth,
  collections,
  confirmation,
  contacts,
  events,
  groups,
  instance,
  mail_settings,
  me,
  oidc,
  principals,
  roles,
  room_requests,
  security_settings,
  users,
)

router = fastapi.APIRouter(prefix='/api/v1')
router.include_router(auth.router)
router.include_router(me.router)
router.include_router(confirmation.router)
router.include_router(oidc.router)
router.include_router(users.router)
router.include_router(api_keys.router)
router.include_router(roles.router)
router.include_router(groups.router)
router.include_router(security_settings.router)
router.include_router(mail_settings.router)
router.include_router(principals.router)
router.include_router(room_requests.router)
router.include_router(collections.router)
router.include_router(events.router)
router.include_router(contacts.router)
router.include_router(audit_log.router)
router.include_router(instance.router)
