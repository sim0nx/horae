"""Shared fixtures: settings with a migrated database (SQLite, and PostgreSQL when configured) and an ASGI client.

PostgreSQL tests run when `HORAE_TEST_DATABASE_URL` points at an empty database (e.g. `postgresql://u:p@host/db`);
otherwise they are skipped. CI provides one.
"""

import os
import pathlib
import sys
from collections.abc import AsyncIterator, Generator, Iterator

import fastapi
import httpx2
import pytest
from alembic.config import Config
from sqlalchemy.ext.asyncio import AsyncSession

from alembic import command
from backend.app import create_app
from backend.auth.confirmation import require_confirmation
from backend.auth.permissions import BuiltinRole
from backend.auth.principal import Principal, get_principal
from backend.db.engine import Database
from backend.db.models import ServiceAccount, ServiceAccountRole, User
from backend.paths import BASE_PATH
from backend.security import secretbox
from backend.services import api_keys as key_service
from backend.services import principals
from backend.services import users as user_service
from backend.settings import ApiKeySettings, DatabaseSettings, LoginSettings, SecuritySettings, Settings, StorageSettings, UiSettings, WebAuthnSettings
from tests.dav import Dav
from tests.live_server import LiveServer, live_server

POSTGRES_URL = os.environ.get('HORAE_TEST_DATABASE_URL')
ORIGIN = 'https://testserver'
STRONG_PASSWORD = 'Correct-Horse-Battery-9'  # noqa: S105  # test-only password meeting the policy


def alembic_config(url: str) -> Config:
  """Alembic config of the project (alembic.ini) for the database at `url`."""
  config = Config(BASE_PATH / 'alembic.ini')
  config.attributes['url'] = url
  config.attributes['configure_logger'] = False
  return config


def migrate(url: str, revision: str = 'head') -> None:
  command.upgrade(alembic_config(url), revision)


def downgrade(url: str, revision: str = 'base') -> None:
  command.downgrade(alembic_config(url), revision)


@pytest.fixture
def anyio_backend() -> str:
  return 'asyncio'


@pytest.fixture(params=['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)])
def db_url(request: pytest.FixtureRequest, tmp_path: pathlib.Path) -> Iterator[str]:
  """An empty database: a fresh SQLite file, or the PostgreSQL test database (reset to empty afterwards)."""
  if request.param == 'sqlite':
    yield f'sqlite:///{tmp_path / "test.db"}'
    return
  if POSTGRES_URL is None or not POSTGRES_URL:
    pytest.skip('HORAE_TEST_DATABASE_URL not set')
  yield POSTGRES_URL
  downgrade(POSTGRES_URL)


@pytest.fixture
def master_key() -> str:
  return secretbox.generate_key()


@pytest.fixture
def settings(db_url: str, master_key: str, tmp_path: pathlib.Path) -> Settings:
  return Settings(
    database=DatabaseSettings(url=db_url),
    security=SecuritySettings(master_key=master_key),
    login=LoginSettings(free_failures=3, max_delay_seconds=60),
    webauthn=WebAuthnSettings(rp_id='testserver', origins=(ORIGIN,)),
    storage=StorageSettings(path=tmp_path / 'data'),
    ui=UiSettings(dist_path=tmp_path / 'no-ui'),  # the UI is tested separately (tests/test_spa.py)
  )


@pytest.fixture(autouse=True)
def _no_config_file_variable(monkeypatch: pytest.MonkeyPatch) -> None:
  """Tests choose their config file themselves; a `HORAE_CONFIG_FILE` of the calling shell must not leak in."""
  monkeypatch.delenv('HORAE_CONFIG_FILE', raising=False)


@pytest.fixture(autouse=True)
def _never_the_real_installation(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
  """Code under test that loads the process settings gets an error, not the config.yaml and database of the developer."""
  if request.module.__name__.endswith('test_settings'):
    return

  def refuse() -> None:
    raise AssertionError('this test would have used the real configuration; replace get_settings where the code looks it up')

  for name, module in list(sys.modules.items()):
    if name.startswith(('backend', 'tools')) and hasattr(module, 'get_settings'):
      monkeypatch.setattr(module, 'get_settings', refuse)


@pytest.fixture
def app(settings: Settings) -> fastapi.FastAPI:
  migrate(settings.database.url)
  return create_app(settings)


@pytest.fixture
async def client(app: fastapi.FastAPI) -> AsyncIterator[httpx2.AsyncClient]:
  async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=ORIGIN) as test_client:
    yield test_client
  await app.state.database.dispose()


@pytest.fixture
async def db(app: fastapi.FastAPI) -> AsyncIterator[AsyncSession]:
  """A session on the app's (migrated) database; commit explicitly. Objects are not refreshed automatically."""
  database = app.state.database
  assert isinstance(database, Database)
  async with database.session() as session:
    yield session


async def make_user(session: AsyncSession, email: str, *roles: BuiltinRole | str, password: str | None = STRONG_PASSWORD) -> User:
  """Create and commit a user with the given (built-in or custom) roles."""
  role_ids = [(await user_service.get_role_by_name(session, str(role))).id for role in roles]
  user = await user_service.create_user(session, None, email=email, full_name=email.split('@', maxsplit=1)[0].title(), password=password, role_ids=role_ids)
  await session.commit()
  return user


async def make_key(session: AsyncSession, owner: User | ServiceAccount, *, read_only: bool = False) -> str:
  """Create and commit an API key; returns the token."""
  if isinstance(owner, User):
    principal = Principal.for_user(owner.id, owner.email, owner.global_permissions)
    _, token = await key_service.create_for_user(
      session, principal, owner, name='test', expires_in_days=None, permissions=None, settings=ApiKeySettings(), read_only=read_only
    )
  else:
    _, token = await key_service.create_for_service_account(session, owner, name='test', expires_in_days=None, settings=ApiKeySettings(), read_only=read_only)
  await session.commit()
  return token


async def make_service_account(session: AsyncSession, name: str, *roles: BuiltinRole | str) -> ServiceAccount:
  """Create and commit a service account with the given (built-in or custom) global roles."""
  account = ServiceAccount(name=name)
  for role in roles:
    account.role_assignments.append(ServiceAccountRole(role=await user_service.get_role_by_name(session, str(role))))
  session.add(account)
  await session.flush()
  await principals.create_for_service_account(session, account)
  await session.commit()
  return account


def act_as(app: fastapi.FastAPI, user: User | None) -> None:
  """Make requests run as `user` without logging in (for endpoint tests that are not about authentication); None = anonymous."""
  if user is None:
    app.dependency_overrides.pop(get_principal, None)
    app.dependency_overrides.pop(require_confirmation, None)
    return
  principal = Principal.for_user(user.id, user.email, user.global_permissions)
  app.dependency_overrides[get_principal] = lambda: principal
  app.dependency_overrides[require_confirmation] = lambda: principal


@pytest.fixture
async def admin(app: fastapi.FastAPI, db: AsyncSession) -> User:
  """An admin user; requests run as this admin."""
  user = await make_user(db, 'admin@example.org', BuiltinRole.ADMIN)
  act_as(app, user)
  return user


@pytest.fixture
async def alice(client: httpx2.AsyncClient, db: AsyncSession) -> Dav:
  """The DAV client of a user with the default calendar and address book."""
  return Dav(client, await make_key(db, await make_user(db, 'alice@example.org')))


@pytest.fixture
async def bob(client: httpx2.AsyncClient, db: AsyncSession) -> Dav:
  """The DAV client of another user."""
  return Dav(client, await make_key(db, await make_user(db, 'bob@example.org')))


@pytest.fixture
def anonymous(client: httpx2.AsyncClient) -> Dav:
  """A DAV client without credentials."""
  return Dav(client)


@pytest.fixture(scope='module', params=['sqlite', pytest.param('postgresql', marks=pytest.mark.postgresql)])
def server(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Generator[LiveServer]:
  """A real server with two accounts, for the end-to-end tests of one file."""
  folder = tmp_path_factory.mktemp('server')
  if request.param == 'sqlite':
    with live_server(folder) as running:
      yield running
  elif POSTGRES_URL is None or not POSTGRES_URL:
    pytest.skip('HORAE_TEST_DATABASE_URL not set')
  else:
    with live_server(folder, POSTGRES_URL) as running:
      yield running
  assert 'Traceback' not in (folder / 'server.log').read_text()
