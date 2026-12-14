"""FastAPI application factory."""

import asyncio
import contextlib
from collections.abc import AsyncGenerator

import fastapi

from backend import __version__
from backend.api import dav, free_busy, health, problems, spa
from backend.api import v1 as api_v1
from backend.api.audit_middleware import AuditMiddleware
from backend.api.compression import CompressionMiddleware
from backend.api.hardening import CalculationTimeMiddleware, RequestSizeLimitMiddleware, SecurityHeadersMiddleware
from backend.api.proxy import ProxyHeadersMiddleware
from backend.auth.oidc import OidcClient
from backend.db.engine import Database
from backend.security.secretbox import SecretBox
from backend.services import mail, notifications  # noqa: F401  # notifications registers how its mail is written
from backend.services.settings_cache import SettingsCache, run_listener
from backend.settings import Settings, get_settings


def create_app(settings: Settings | None = None) -> fastapi.FastAPI:
  """Build the application.

  The database schema is not touched here: migrations run before the server starts (`scripts/serve.sh`).

  Args:
    settings: Settings to use; defaults to the process settings (config.yaml and environment).

  Returns:
    The ASGI application.

  Raises:
    ValueError: If `security.master_key` is not set (the application refuses to start without it).
  """
  settings = settings or get_settings()
  secretbox = SecretBox.from_key(settings.security.master_key_bytes())
  database = Database(settings.database.url)

  @contextlib.asynccontextmanager
  async def lifespan(_app: fastapi.FastAPI) -> AsyncGenerator[None]:
    listener = asyncio.create_task(run_listener(_app.state.settings_cache))
    sender = asyncio.create_task(mail.run_sender(database, settings, secretbox))
    yield
    for task in (listener, sender):
      task.cancel()
      with contextlib.suppress(asyncio.CancelledError):
        await task
    await database.dispose()

  docs = settings.server.debug
  app = fastapi.FastAPI(
    title='horae',
    version=__version__,
    lifespan=lifespan,
    docs_url='/api/docs' if docs else None,
    redoc_url=None,
    openapi_url='/api/openapi.json' if docs else None,
  )
  app.state.settings = settings
  app.state.database = database
  app.state.secretbox = secretbox
  app.state.oidc = OidcClient(settings.oidc) if settings.oidc.enabled else None
  app.state.settings_cache = SettingsCache(database, settings.storage.path / '.settings-stamp', settings.database.settings_check_seconds)

  problems.install(app)
  # innermost: records state-changing API requests after the response, with the principal the handlers resolved
  app.add_middleware(AuditMiddleware, database_getter=lambda: app.state.database)
  app.add_middleware(CalculationTimeMiddleware)
  app.add_middleware(CompressionMiddleware)  # inside the security headers, which then also cover compressed answers
  # added last = outermost: limits apply before anything reads the body, headers cover every response
  app.add_middleware(RequestSizeLimitMiddleware, settings_getter=lambda: app.state.settings)
  app.add_middleware(SecurityHeadersMiddleware)
  # outermost: everything inside (throttling, audit) sees the real client address
  app.add_middleware(ProxyHeadersMiddleware, trusted_proxies=settings.server.trusted_proxies, trust_unix_socket=settings.server.trust_unix_socket)
  app.include_router(health.router)
  app.include_router(api_v1.router)
  dav.install(app)
  if settings.dav.public_free_busy:
    free_busy.install(app)
  spa.install(app, settings.ui.dist_path)  # last: its catch-all route answers every remaining GET

  return app
