"""HTTP entry points of the DAV server: `/dav/` (only for accounts) and the well-known URLs."""

import logging
from collections.abc import AsyncIterable, AsyncIterator, Awaitable, Callable

import fastapi
import sqlalchemy.exc
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import RedirectResponse

from backend.api import state as app_state
from backend.api.problems import Problem
from backend.dav import auth, control, methods, reports, resources, urls, xml
from backend.dav.context import Context, SessionStream
from backend.dav.errors import DavError
from backend.db.engine import Database

logger = logging.getLogger(__name__)

Handler = Callable[[Context], Awaitable[fastapi.Response]]

HANDLERS: dict[str, Handler] = {
  'OPTIONS': methods.options,
  'GET': methods.get,
  'HEAD': methods.get,
  'PUT': methods.put,
  'POST': methods.post,
  'DELETE': methods.delete,
  'PROPFIND': methods.propfind,
  'PROPPATCH': methods.proppatch,
  'MKCOL': methods.mkcol,
  'MKCALENDAR': methods.mkcol,
  'COPY': methods.copy_or_move,
  'MOVE': methods.copy_or_move,
  'REPORT': reports.report,
  'ACL': control.acl,
  'LOCK': control.lock,
  'UNLOCK': control.unlock,
  'BIND': control.bind,
  'UNBIND': control.unbind,
  'REBIND': control.rebind,
}
METHODS = list(HANDLERS)


def error_response(error: DavError) -> fastapi.Response:
  """Answer a refused request as RFC 4918 §16 describes.

  Args:
    error: The error.

  Returns:
    A `DAV:error` document if a precondition was violated, else plain text.
  """
  if error.status == 304:
    return fastapi.Response(status_code=304, headers=error.headers)
  body = error.body()
  if body is not None:
    return fastapi.Response(xml.to_bytes(body), error.status, error.headers, media_type=xml.MEDIA_TYPE)
  return fastapi.Response(f'{error.message}\n', error.status, error.headers, media_type='text/plain')


async def _run(request: fastapi.Request, database: Database, body: bytes) -> fastapi.Response:
  session = database.session()
  try:
    response = await _answer(request, session, body)
  except BaseException:
    await session.close()
    raise
  if isinstance(response, SessionStream) and response.status_code < 400:
    # the body is still being produced from the session: it closes with the last byte
    response.body_iterator = _closing(response.body_iterator, session)
  else:
    await session.close()
  return response


async def _closing(chunks: AsyncIterable[str | bytes | memoryview], session: AsyncSession) -> AsyncIterator[str | bytes | memoryview]:
  try:
    async for chunk in chunks:
      yield chunk
  finally:
    await session.close()


async def _answer(request: fastapi.Request, session: AsyncSession, body: bytes) -> fastapi.Response:
  try:
    login = await auth.authenticate(request, session)
    request.state.principal = login.principal
    ctx = Context(request, session, app_state.settings(request), login.caller, body)
    response = await _handler(request)(ctx)
    if response.status_code < 400:
      await session.commit()
    else:
      await session.rollback()
  except DavError as exc:
    await session.rollback()
    return error_response(exc)
  except Problem as exc:
    await session.rollback()
    headers = {'Retry-After': str(exc.extensions['retry_after'])} if 'retry_after' in exc.extensions else {}
    return error_response(DavError(exc.status, exc.detail or exc.title, headers=headers))
  except sqlalchemy.exc.IntegrityError:
    # two requests created the same name or grant at the same time; the second one lost
    await session.rollback()
    logger.warning('conflicting write on %s %s', request.method, request.url.path)
    return error_response(DavError(409, 'another request changed this resource at the same time'))
  except sqlalchemy.exc.DataError:  # e.g. a NUL character in the user name
    await session.rollback()
    return error_response(DavError(400, 'a value is not possible here'))
  except BaseException:
    await session.rollback()
    raise
  return response


async def serve(request: fastapi.Request) -> fastapi.Response:
  """Every request below `/dav/`. Without an account the answer is always 401, whatever the method and URL.

  Args:
    request: The request.

  Returns:
    The response.
  """
  response = await _run(request, app_state.database(request), await request.body())
  response.headers.setdefault('DAV', methods.DAV_CLASSES)
  return response


def _raw_path(request: fastapi.Request) -> str:
  raw = request.scope.get('raw_path')
  return bytes(raw).partition(b'?')[0].decode('ascii', 'replace') if isinstance(raw, bytes) else request.url.path


def _handler(request: fastapi.Request) -> Handler:
  allowed = methods.allowed_methods(resources.decode_path(_raw_path(request)))
  if request.method not in allowed:
    raise DavError(405, f'{request.method} is not possible here', headers={'Allow': ', '.join(allowed)})
  return HANDLERS[request.method]


async def well_known(_request: fastapi.Request) -> fastapi.Response:
  """`/.well-known/caldav` and `/.well-known/carddav` (RFC 6764 §5).

  Args:
    _request: The request.

  Returns:
    A redirect to the DAV root.
  """
  return RedirectResponse(urls.ROOT, 301, headers={'Cache-Control': 'max-age=86400'})


def install(app: fastapi.FastAPI) -> None:
  """Register the routes.

  Args:
    app: The application.
  """
  for service in ('caldav', 'carddav'):
    app.add_route(f'/.well-known/{service}', well_known, methods=['GET', 'HEAD', 'PROPFIND', 'OPTIONS', 'POST', 'REPORT'], include_in_schema=False)
  app.add_route('/dav', serve, methods=METHODS, include_in_schema=False)
  app.add_route('/dav/{path:path}', serve, methods=METHODS, include_in_schema=False)
