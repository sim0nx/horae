"""RFC 9457 problem details (`application/problem+json`) for every error response."""

import http
import logging

import fastapi
import fastapi.exception_handlers
import fastapi.exceptions
import sqlalchemy.exc
import starlette.exceptions

from backend.api.hardening import DEFAULT_HEADERS
from backend.dav.errors import DavError

logger = logging.getLogger(__name__)

PROBLEM_MEDIA_TYPE = 'application/problem+json'


class Problem(Exception):  # noqa: N818  # named after the RFC 9457 concept
  """Raise to answer with a problem+json response.

  Args:
    status: HTTP status code.
    title: Short, human-readable summary of the problem type.
    detail: Explanation specific to this occurrence.
    headers: Extra response headers.
    **extensions: Extra members of the problem object (`retry_after` also sets `Retry-After`).
  """

  def __init__(self, status: int, title: str, detail: str | None = None, *, headers: dict[str, str] | None = None, **extensions: object) -> None:
    super().__init__(title if detail is None else f'{title}: {detail}')
    self.status = status
    self.title = title
    self.detail = detail
    self.headers = headers or {}
    self.extensions = extensions


def problem_response(status: int, title: str, detail: str | None = None, **extensions: object) -> fastapi.responses.JSONResponse:
  """A problem+json response.

  Args:
    status: HTTP status code.
    title: Short summary.
    detail: Explanation specific to this occurrence.
    **extensions: Extra members of the problem object.

  Returns:
    The response.
  """
  body: dict[str, object] = {'type': 'about:blank', 'title': title, 'status': status}
  if detail is not None:
    body['detail'] = detail
  body.update(extensions)
  return fastapi.responses.JSONResponse(body, status_code=status, media_type=PROBLEM_MEDIA_TYPE)


def install(app: fastapi.FastAPI) -> None:
  """Register handlers so that all errors (including unexpected ones) are problem+json without internals.

  Args:
    app: The application.
  """

  @app.exception_handler(Problem)
  async def _problem(_request: fastapi.Request, exc: Problem) -> fastapi.responses.JSONResponse:
    response = problem_response(exc.status, exc.title, exc.detail, **exc.extensions)
    response.headers.update(exc.headers)
    if 'retry_after' in exc.extensions:
      response.headers['Retry-After'] = str(exc.extensions['retry_after'])
    return response

  @app.exception_handler(DavError)
  async def _dav(_request: fastapi.Request, exc: DavError) -> fastapi.responses.JSONResponse:
    # the services shared with the DAV tree raise these; the precondition tells clients what exactly was violated
    condition = exc.condition.rpartition('}')[2] if exc.condition is not None else None
    extensions = {'condition': condition} if condition is not None else {}
    return problem_response(exc.status, http.HTTPStatus(exc.status).phrase, exc.message, **extensions)

  @app.exception_handler(sqlalchemy.exc.DataError)
  async def _data(_request: fastapi.Request, _exc: sqlalchemy.exc.DataError) -> fastapi.responses.JSONResponse:
    return problem_response(422, 'Validation failed', 'a value is not possible here')  # e.g. a NUL character or a huge number

  @app.exception_handler(starlette.exceptions.HTTPException)
  async def _http(_request: fastapi.Request, exc: starlette.exceptions.HTTPException) -> fastapi.responses.Response:
    title = http.HTTPStatus(exc.status_code).phrase
    detail = exc.detail if exc.detail and exc.detail != title else None
    response = problem_response(exc.status_code, title, detail)
    if exc.headers is not None:
      response.headers.update(exc.headers)
    return response

  @app.exception_handler(fastapi.exceptions.RequestValidationError)
  async def _validation(_request: fastapi.Request, exc: fastapi.exceptions.RequestValidationError) -> fastapi.responses.JSONResponse:
    errors = [{'loc': list(error.get('loc', ())), 'msg': error.get('msg', ''), 'type': error.get('type', '')} for error in exc.errors()]
    return problem_response(422, 'Validation failed', errors=errors)

  @app.exception_handler(Exception)
  async def _unexpected(request: fastapi.Request, exc: Exception) -> fastapi.responses.JSONResponse:
    logger.error('unhandled error on %s %s', request.method, request.url.path, exc_info=exc)
    response = problem_response(500, 'Internal Server Error')
    # this handler runs in Starlette's outermost error middleware, outside SecurityHeadersMiddleware
    response.headers.update({name.decode(): value.decode() for name, value in DEFAULT_HEADERS.items()})
    response.headers['Cache-Control'] = 'no-store'
    return response
