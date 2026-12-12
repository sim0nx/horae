"""Typed access to the objects `create_app()` stores on `app.state` (Starlette's state is untyped)."""

from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
  import fastapi

  from backend.auth.oidc import OidcClient
  from backend.db.engine import Database
  from backend.security.secretbox import SecretBox
  from backend.services.settings_cache import SettingsCache
  from backend.settings import Settings


def settings(request: 'fastapi.Request') -> 'Settings':
  """Application settings.

  Args:
    request: The current request.

  Returns:
    The settings the app was created with.
  """
  return cast('Settings', request.app.state.settings)


def database(request: 'fastapi.Request') -> 'Database':
  """The database (async engine and session factory).

  Args:
    request: The current request.

  Returns:
    The application's database.
  """
  return cast('Database', request.app.state.database)


def secretbox(request: 'fastapi.Request') -> 'SecretBox':
  """Master-key encryption of secrets at rest.

  Args:
    request: The current request.

  Returns:
    The application's secret box.
  """
  return cast('SecretBox', request.app.state.secretbox)


def oidc(request: 'fastapi.Request') -> 'OidcClient | None':
  """The OIDC relying party.

  Args:
    request: The current request.

  Returns:
    The client, or None when single sign-on is disabled.
  """
  return cast('OidcClient | None', request.app.state.oidc)


def settings_cache(request: 'fastapi.Request') -> 'SettingsCache':
  """Settings stored in the database, cached per worker.

  Args:
    request: The current request.

  Returns:
    The cache.
  """
  return cast('SettingsCache', request.app.state.settings_cache)
