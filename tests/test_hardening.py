"""Tests for security headers, request size limits and problem details."""

import json
from collections.abc import AsyncIterator

import fastapi
import httpx2
import pytest

from backend.api.problems import Problem
from backend.app import create_app
from backend.settings import LimitsSettings, Settings
from tests.conftest import ORIGIN, migrate

pytestmark = pytest.mark.anyio

SECURITY_HEADERS = {
  'x-content-type-options': 'nosniff',
  'referrer-policy': 'no-referrer',
  'x-frame-options': 'DENY',
  'cross-origin-opener-policy': 'same-origin',
  'cross-origin-resource-policy': 'same-origin',
}


def _app_with_probe_routes(settings: Settings) -> fastapi.FastAPI:
  migrate(settings.database.url)
  app = create_app(settings.model_copy(update={'limits': LimitsSettings(max_import_mb=1, max_body_kb=16)}))

  @app.post('/api/v1/echo')
  async def echo(request: fastapi.Request) -> dict[str, int]:
    return {'size': len(await request.body())}

  @app.get('/api/v1/problem')
  async def problem() -> None:
    raise Problem(409, 'Conflict', 'already there', retry_after=7, field='name')

  @app.get('/api/v1/items/{item_id}')
  async def item(item_id: int) -> dict[str, int]:
    return {'id': item_id}

  @app.get('/api/v1/boom')
  async def boom() -> None:
    raise RuntimeError('secret internals')

  return app


@pytest.fixture
def probe_app(settings: Settings) -> fastapi.FastAPI:
  return _app_with_probe_routes(settings)  # sync fixture: Alembic's env.py runs its own event loop


@pytest.fixture
async def probe_client(probe_app: fastapi.FastAPI) -> AsyncIterator[httpx2.AsyncClient]:
  app = probe_app
  # raise_app_exceptions=False: the 500 handler answers like in production instead of re-raising into the test
  transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
  async with httpx2.AsyncClient(transport=transport, base_url=ORIGIN) as client:
    yield client
  await app.state.database.dispose()


@pytest.mark.parametrize('path', ['/healthz', '/api/v1/does-not-exist', '/dav/x/', '/api/v1/problem'])
async def test_security_headers_on_every_response(probe_client: httpx2.AsyncClient, path: str) -> None:
  response = await probe_client.get(path)

  for name, value in SECURITY_HEADERS.items():
    assert response.headers[name] == value, name
  assert response.headers['content-security-policy'].startswith("default-src 'none'")
  assert 'publickey-credentials' not in response.headers['permissions-policy']  # WebAuthn stays allowed
  assert 'strict-transport-security' not in response.headers  # set by the TLS-terminating proxy


async def test_api_responses_are_not_cached(probe_client: httpx2.AsyncClient) -> None:
  assert (await probe_client.get('/api/v1/items/1')).headers['cache-control'] == 'no-store'


async def test_problem_details(probe_client: httpx2.AsyncClient) -> None:
  response = await probe_client.get('/api/v1/problem')

  assert response.status_code == 409
  assert response.headers['content-type'] == 'application/problem+json'
  assert response.headers['retry-after'] == '7'
  assert response.json() == {'type': 'about:blank', 'title': 'Conflict', 'status': 409, 'detail': 'already there', 'retry_after': 7, 'field': 'name'}


async def test_validation_errors_are_problems(probe_client: httpx2.AsyncClient) -> None:
  response = await probe_client.get('/api/v1/items/abc')

  assert response.status_code == 422
  assert response.headers['content-type'] == 'application/problem+json'
  body = response.json()
  assert body['title'] == 'Validation failed'
  assert body['errors'][0]['loc'] == ['path', 'item_id']


async def test_unexpected_errors_hide_internals(probe_client: httpx2.AsyncClient, caplog: pytest.LogCaptureFixture) -> None:
  response = await probe_client.get('/api/v1/boom')

  assert response.status_code == 500
  assert response.json() == {'type': 'about:blank', 'title': 'Internal Server Error', 'status': 500}
  assert 'secret internals' not in response.text
  assert response.headers['x-content-type-options'] == 'nosniff'
  assert response.headers['cache-control'] == 'no-store'
  assert 'unhandled error on GET /api/v1/boom' in caplog.text


async def test_declared_oversized_body_is_refused_early(probe_client: httpx2.AsyncClient) -> None:
  response = await probe_client.post('/api/v1/echo', content=b'x' * (16 * 1024 + 1))

  assert response.status_code == 413
  assert response.headers['content-type'] == 'application/problem+json'
  assert json.loads(response.text)['detail'] == f'the request body exceeds {16 * 1024} bytes'


async def test_import_path_has_its_own_limit(probe_client: httpx2.AsyncClient) -> None:
  # under the import limit the real route answers (401 without a session); over it the body is refused
  path = '/api/v1/collections/00000000-0000-0000-0000-000000000000/import'
  assert (await probe_client.post(path, content=b'x' * (512 * 1024))).status_code == 401
  assert (await probe_client.post(path, content=b'x' * (1024 * 1024 + 1))).status_code == 413


async def test_streamed_body_over_the_limit_is_refused(probe_client: httpx2.AsyncClient) -> None:
  async def chunks():
    for _ in range(3):
      yield b'x' * (8 * 1024)

  response = await probe_client.post('/api/v1/echo', content=chunks())  # chunked: no Content-Length

  assert response.status_code == 413


async def test_unknown_route_with_oversized_body_says_not_found(probe_client: httpx2.AsyncClient) -> None:
  assert (await probe_client.post('/api/v1/nothing', content=b'x' * (64 * 1024))).status_code == 404


def test_app_refuses_to_start_without_master_key(settings: Settings) -> None:
  with pytest.raises(ValueError, match='master_key is not set'):
    create_app(settings.model_copy(update={'security': settings.security.model_copy(update={'master_key': None})}))


async def test_docs_only_in_debug(settings: Settings) -> None:
  for debug, status in ((False, 404), (True, 200)):
    app = create_app(settings.model_copy(update={'server': settings.server.model_copy(update={'debug': debug})}))
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=ORIGIN) as client:
      assert (await client.get('/api/openapi.json')).status_code == status
    await app.state.database.dispose()
