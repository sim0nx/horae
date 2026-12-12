"""Tests for serving the web UI (committed Vite build, per-request CSP nonce)."""

import pathlib
import re
from collections.abc import AsyncIterator

import fastapi
import httpx2
import pytest

from backend.api import spa
from backend.app import create_app
from backend.paths import BASE_PATH
from backend.settings import Settings, UiSettings
from tests.conftest import ORIGIN, migrate

pytestmark = pytest.mark.anyio

INDEX = '<!doctype html><meta name="csp-nonce" content="__CSP_NONCE__"><script type="module" src="/assets/app-abc.js"></script>'


@pytest.fixture
def dist(tmp_path: pathlib.Path) -> pathlib.Path:
  path = tmp_path / 'dist'
  (path / 'assets').mkdir(parents=True)
  (path / 'index.html').write_text(INDEX, encoding='utf-8')
  (path / 'assets' / 'app-abc.js').write_text('console.log(1)\n', encoding='utf-8')
  return path


@pytest.fixture
def ui_app(settings: Settings, dist: pathlib.Path) -> fastapi.FastAPI:
  migrate(settings.database.url)  # sync fixture: Alembic's env.py runs its own event loop
  return create_app(settings.model_copy(update={'ui': UiSettings(dist_path=dist)}))


@pytest.fixture
async def ui_client(ui_app: fastapi.FastAPI) -> AsyncIterator[httpx2.AsyncClient]:
  app = ui_app
  async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=ORIGIN) as client:
    yield client
  await app.state.database.dispose()


@pytest.mark.parametrize('path', ['/', '/calendar/', '/collections/0192/', '/contacts/?q=x', '/admin/users/123'])
async def test_client_routes_get_the_shell_with_a_fresh_nonce(ui_client: httpx2.AsyncClient, path: str) -> None:
  first, second = await ui_client.get(path), await ui_client.get(path)

  assert first.status_code == 200
  assert first.headers['content-type'].startswith('text/html')
  nonce = re.search(r'content="([^"]+)"', first.text)
  assert nonce is not None
  assert nonce.group(1) != spa.NONCE_PLACEHOLDER
  assert nonce.group(1) not in second.text  # one nonce per response
  policy = first.headers['content-security-policy']
  assert f"style-src 'self' 'nonce-{nonce.group(1)}'" in policy
  assert "script-src 'self';" in policy
  assert 'unsafe' not in policy
  assert first.headers['cache-control'] == 'no-store'


async def test_assets_are_immutable(ui_client: httpx2.AsyncClient) -> None:
  response = await ui_client.get('/assets/app-abc.js')

  assert response.status_code == 200
  assert response.headers['cache-control'] == 'public, max-age=31536000, immutable'
  assert (await ui_client.get('/assets/missing.js')).status_code == 404
  assert (await ui_client.get('/assets/../index.html')).status_code == 404


@pytest.mark.parametrize(
  'path',
  ['/api/v1/nothing', '/api', '/freebusy/x.ifb', '/.well-known/x', '/favicon.ico', '/healthz/x'],
)
async def test_reserved_paths_and_top_level_files_are_not_the_shell(ui_client: httpx2.AsyncClient, path: str) -> None:
  response = await ui_client.get(path)

  assert response.status_code == 404
  assert response.headers['content-type'] == 'application/problem+json'


@pytest.mark.parametrize('method', ['POST', 'PUT', 'DELETE'])
async def test_unknown_reserved_paths_are_404_for_every_method(ui_client: httpx2.AsyncClient, method: str) -> None:
  # the catch-all only takes GET/HEAD; it must not turn other methods below reserved prefixes into 405
  response = await ui_client.request(method, '/api/v1/nothing/x')

  assert response.status_code == 404
  assert response.headers['content-type'] == 'application/problem+json'
  assert (await ui_client.request(method, '/some/client/route')).status_code == 405  # outside: still the shell's path


async def test_health_still_answers(ui_client: httpx2.AsyncClient) -> None:
  assert (await ui_client.get('/healthz')).status_code == 200


def test_missing_build_serves_no_ui(settings: Settings, tmp_path: pathlib.Path) -> None:
  app = create_app(settings.model_copy(update={'ui': UiSettings(dist_path=tmp_path / 'absent')}))

  assert not any(getattr(route, 'path', '') == '/{path:path}' for route in app.routes)
  assert isinstance(app, fastapi.FastAPI)


def test_committed_build_has_the_nonce_placeholder() -> None:
  index = (BASE_PATH / 'frontend' / 'dist' / 'index.html').read_text(encoding='utf-8')

  assert spa.NONCE_PLACEHOLDER in index
  assert '<script>' not in index  # no inline scripts (CSP: script-src 'self')
