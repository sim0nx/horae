import httpx2
import pytest

pytestmark = pytest.mark.anyio


async def test_healthz_checks_the_database(client: httpx2.AsyncClient) -> None:
  response = await client.get('/healthz')

  assert response.status_code == 200
  assert response.json() == {'status': 'ok'}
