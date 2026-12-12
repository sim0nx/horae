"""`/freebusy/<secret>.ifb`: the busy times of a calendar whose owner switched this on (see `services.free_busy_links`).

The route exists only with `dav.public_free_busy`. It says nothing about whose calendar it is, and the answer for a
wrong address is that of any URL that does not exist.
"""

import fastapi

from backend.api import state as app_state
from backend.services import free_busy_links

PREFIX = '/freebusy/'
HEADERS = {'Cache-Control': 'no-store', 'X-Robots-Tag': 'noindex, nofollow'}


async def free_busy(request: fastapi.Request) -> fastapi.Response:
  """Answer with the busy times.

  Args:
    request: The request.

  Returns:
    A VFREEBUSY, or 404.
  """
  token = str(request.path_params['name']).removesuffix('.ifb')
  async with app_state.database(request).session() as session:
    text = await free_busy_links.busy_times(session, token, limit=app_state.settings(request).dav.max_instances)
  if text is None:
    return fastapi.Response('not found\n', 404, HEADERS, media_type='text/plain')
  return fastapi.Response(text, headers=HEADERS, media_type='text/calendar; charset=utf-8')


def install(app: fastapi.FastAPI) -> None:
  """Register the route.

  Args:
    app: The application.
  """
  app.add_route(f'{PREFIX}{{name}}', free_busy, methods=['GET', 'HEAD'], include_in_schema=False)
