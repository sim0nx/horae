"""`/freebusy/<secret>.ifb`: the busy times of a calendar whose owner switched this on (see `services.free_busy_links`).

The route exists only with `dav.public_free_busy`. It says nothing about whose calendar it is, and the answer for a
wrong address is that of any URL that does not exist. Addresses are rate limited per client address, so they cannot
be used for unlimited database work; a valid address refunds the attempt, like a successful sign-in.
"""

import fastapi

from backend.api import state as app_state
from backend.auth import sessions, throttle
from backend.services import free_busy_links

PREFIX = '/freebusy/'
HEADERS = {'Cache-Control': 'no-store', 'X-Robots-Tag': 'noindex, nofollow'}
# the secrets are 43 characters; longer ones cannot be valid, so they never reach the database
MAX_TOKEN = 64


def _text(message: str, status: int, headers: dict[str, str] | None = None) -> fastapi.Response:
  return fastapi.Response(message, status, {**HEADERS, **(headers or {})}, media_type='text/plain')


async def free_busy(request: fastapi.Request) -> fastapi.Response:
  """Answer with the busy times.

  Args:
    request: The request.

  Returns:
    A VFREEBUSY, or 404.
  """
  token = str(request.path_params['name']).removesuffix('.ifb')
  if len(token) > MAX_TOKEN:
    return _text('not found\n', 404)
  settings = app_state.settings(request)
  key = throttle.freebusy_key(sessions.client_ip(request))
  wait = await throttle.reserve(app_state.database(request), [key], settings.login)
  if wait is not None:
    return _text(f'too many requests, retry in {wait} seconds\n', 429, {'Retry-After': str(wait)})
  async with app_state.database(request).session() as session:
    text = await free_busy_links.busy_times(session, token, limit=settings.dav.max_instances)
    if text is not None:
      await throttle.succeeded(session, [key])
      await session.commit()  # the refund must survive; closing the session alone would roll it back
  if text is None:
    return _text('not found\n', 404)
  return fastapi.Response(text, headers=HEADERS, media_type='text/calendar; charset=utf-8')


def install(app: fastapi.FastAPI) -> None:
  """Register the route.

  Args:
    app: The application.
  """
  app.add_route(f'{PREFIX}{{name}}', free_busy, methods=['GET', 'HEAD'], include_in_schema=False)
