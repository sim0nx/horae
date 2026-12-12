"""Liveness/readiness endpoint."""

import fastapi
import sqlalchemy as sa

from backend.db.engine import DbSession

router = fastapi.APIRouter()


@router.get('/healthz', include_in_schema=False)
async def healthz(session: DbSession) -> dict[str, str]:
  """Report healthy if the database answers.

  Args:
    session: Database session of the request.

  Returns:
    `{"status": "ok"}`.
  """
  await session.execute(sa.text('SELECT 1'))
  return {'status': 'ok'}
