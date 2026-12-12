"""The web UI: the committed Vite build (`ui.dist_path`) served by the app.

`index.html` is rendered per request with a fresh CSP nonce: Vuetify injects its theme colours as an inline
`<style>` element and reads the nonce from `<meta name="csp-nonce">`. Scripts and every other style come from
`'self'` only. Hashed files under `/assets/` are immutable; every other path that is not part of the API or the DAV
tree answers with the app shell, so client-side routes (e.g. `/calendar`) work on reload.
"""

from __future__ import annotations

import logging
import secrets
from typing import TYPE_CHECKING, override

import fastapi
import fastapi.responses
import fastapi.routing
import fastapi.staticfiles
from starlette.routing import Match

from backend.api.problems import Problem

if TYPE_CHECKING:
  import pathlib

  from starlette.responses import Response
  from starlette.types import Scope

logger = logging.getLogger(__name__)

NONCE_PLACEHOLDER = '__CSP_NONCE__'
# path prefixes owned by other routers: unknown paths below them are a 404, never the app shell
RESERVED_PREFIXES = ('api', 'dav', 'freebusy', '.well-known', 'assets', 'healthz')
ASSET_HEADERS = {'Cache-Control': 'public, max-age=31536000, immutable', 'X-Content-Type-Options': 'nosniff'}


def content_security_policy(nonce: str) -> str:
  """The CSP of the app shell: nothing inline except the nonce'd theme style.

  Args:
    nonce: The per-response nonce.

  Returns:
    The Content-Security-Policy header value.
  """
  return '; '.join(
    (
      "default-src 'none'",
      "script-src 'self'",
      f"style-src 'self' 'nonce-{nonce}'",
      "img-src 'self' data:",  # contact photos embedded in vCards
      "font-src 'self'",
      "connect-src 'self'",
      "manifest-src 'self'",
      "form-action 'self'",
      "frame-ancestors 'none'",
      "base-uri 'none'",
    )
  )


class _Assets(fastapi.staticfiles.StaticFiles):
  """Vite's content-hashed output: cache forever."""

  @override
  async def get_response(self, path: str, scope: Scope) -> Response:
    response = await super().get_response(path, scope)
    if response.status_code == 200:
      response.headers.update(ASSET_HEADERS)
    return response


class _ShellRoute(fastapi.routing.APIRoute):
  """The catch-all route; it does not match below the reserved prefixes.

  Without this, a POST to an unknown API path would match the catch-all by path only and answer 405 instead of 404.
  """

  @override
  def matches(self, scope: Scope) -> tuple[Match, Scope]:
    """No match for reserved prefixes, so the router answers 404 for any method.

    Args:
      scope: ASGI connection scope.

    Returns:
      The match result and the child scope.
    """
    match, child_scope = super().matches(scope)
    if match is not Match.NONE and child_scope['path_params']['path'].split('/', 1)[0] in RESERVED_PREFIXES:
      return Match.NONE, {}
    return match, child_scope


def install(app: fastapi.FastAPI, dist_path: pathlib.Path) -> None:
  """Serve the UI from `dist_path`; without a build (e.g. a backend-only checkout) only a warning is logged.

  Args:
    app: The application.
    dist_path: The Vite build folder (holding `index.html` and `assets/`).
  """
  index_file = dist_path / 'index.html'
  if not index_file.is_file():
    logger.warning('web UI not found at %s; only the API and the DAV tree are served', dist_path)
    return
  template = index_file.read_text(encoding='utf-8')
  if NONCE_PLACEHOLDER not in template:
    logger.warning('%s has no CSP nonce placeholder; the UI theme styles will be blocked', index_file)

  app.mount('/assets', _Assets(directory=dist_path / 'assets', check_dir=False), name='ui-assets')

  async def app_shell(path: str) -> fastapi.responses.HTMLResponse:
    # top-level files such as /favicon.ico are not client-side routes (reserved prefixes never get here: _ShellRoute)
    if '/' not in path and '.' in path:
      raise Problem(404, 'Not Found')
    nonce = secrets.token_urlsafe(18)
    return fastapi.responses.HTMLResponse(
      template.replace(NONCE_PLACEHOLDER, nonce),
      headers={
        'Content-Security-Policy': content_security_policy(nonce),
        'Cache-Control': 'no-store',  # carries a one-time nonce
        'X-Content-Type-Options': 'nosniff',
        'Referrer-Policy': 'same-origin',
      },
    )

  app.router.add_api_route('/{path:path}', app_shell, methods=['GET', 'HEAD'], include_in_schema=False, route_class_override=_ShellRoute)
