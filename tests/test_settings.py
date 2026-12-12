"""Tests for backend.settings."""

import base64
import pathlib

import pydantic
import pytest

from backend import settings as settings_module
from backend.paths import BASE_PATH


def test_defaults() -> None:
  settings = settings_module.Settings()

  assert settings.database.url == f'sqlite:///{BASE_PATH / "data/horae.db"}'
  assert settings.security.master_key is None
  assert settings.server.debug is False
  assert settings.server.trusted_proxies == ('127.0.0.1',)


@pytest.mark.parametrize(
  ('url', 'expected'),
  [
    ('sqlite:///rel/x.db', f'sqlite:///{BASE_PATH / "rel/x.db"}'),
    ('sqlite:////abs/x.db', 'sqlite:////abs/x.db'),
    # three slashes with the project root spelled out: meant as absolute, the root is not repeated
    (f'sqlite:///{str(BASE_PATH / "data/horae.db").lstrip("/")}', f'sqlite:///{BASE_PATH / "data/horae.db"}'),
    (f'sqlite:///{BASE_PATH / "data/horae.db"}', f'sqlite:///{BASE_PATH / "data/horae.db"}'),
    ('sqlite:///:memory:', 'sqlite:///:memory:'),
    ('postgresql://u@h/db', 'postgresql://u@h/db'),
  ],
)
def test_sqlite_relative_paths_resolve_against_project_root(url: str, expected: str) -> None:
  assert settings_module.Settings.model_validate({'database': {'url': url}}).database.url == expected


def test_load_settings_ignores_unknown_top_level_keys(tmp_path: pathlib.Path) -> None:
  config = tmp_path / 'config.yaml'
  config.write_text('debug: true\nother_tool: {key: x}\nserver:\n  debug: true\n  trusted_proxies: [10.0.0.1]\n')

  settings = settings_module.load_settings(config)

  assert settings.server.debug is True
  assert settings.server.trusted_proxies == ('10.0.0.1',)


def test_unknown_keys_inside_sections_are_rejected(tmp_path: pathlib.Path) -> None:
  config = tmp_path / 'config.yaml'
  config.write_text('server:\n  debgu: true\n')

  with pytest.raises(pydantic.ValidationError):
    settings_module.load_settings(config)


def test_empty_file_uses_defaults(tmp_path: pathlib.Path) -> None:
  config = tmp_path / 'config.yaml'
  config.write_text('')

  assert settings_module.load_settings(config).model_dump() == settings_module.Settings().model_dump()


def test_config_file_is_the_project_root_config_yaml(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
  config = tmp_path / 'config.yaml'
  config.write_text('server: {debug: true}\n')
  monkeypatch.setattr(settings_module, 'CONFIG_PATH', config)
  monkeypatch.setenv('HORAE_CONFIG', str(tmp_path / 'ignored.yaml'))  # not the pointer variable

  assert settings_module.load_settings().server.debug is True


def test_config_file_variable_names_another_file(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
  root = tmp_path / 'config.yaml'
  root.write_text('server: {debug: true}\n')
  other = tmp_path / 'other.yaml'
  other.write_text('server: {public_url: https://dav.example.org}\n')
  monkeypatch.setattr(settings_module, 'CONFIG_PATH', root)
  monkeypatch.setenv('HORAE_CONFIG_FILE', str(other))

  settings = settings_module.load_settings()

  assert settings.server.public_url == 'https://dav.example.org'
  assert settings.server.debug is False  # the project root file is not read


@pytest.mark.parametrize('value', ['none', 'None', ' NONE '])
def test_config_file_variable_none_reads_no_file(value: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
  root = tmp_path / 'config.yaml'
  root.write_text('server: {debug: true}\n')
  monkeypatch.setattr(settings_module, 'CONFIG_PATH', root)
  monkeypatch.setenv('HORAE_CONFIG_FILE', value)
  monkeypatch.setenv('HORAE_SERVER__PUBLIC_URL', 'https://dav.example.org')

  settings = settings_module.load_settings()

  assert settings.config_file is None
  assert settings.server.debug is False
  assert settings.server.public_url == 'https://dav.example.org'


def test_config_file_variable_must_name_an_existing_file(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
  monkeypatch.setenv('HORAE_CONFIG_FILE', str(tmp_path / 'missing.yaml'))

  with pytest.raises(FileNotFoundError, match=r'missing\.yaml'):
    settings_module.load_settings()


def test_explicit_path_wins_over_the_config_file_variable(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
  config = tmp_path / 'given.yaml'
  config.write_text('server: {debug: true}\n')
  monkeypatch.setenv('HORAE_CONFIG_FILE', 'none')

  assert settings_module.load_settings(config).server.debug is True


def test_without_config_file_environment_and_defaults_apply(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
  monkeypatch.setattr(settings_module, 'CONFIG_PATH', tmp_path / 'absent.yaml')
  monkeypatch.setenv('HORAE_SERVER__PUBLIC_URL', 'https://dav.example.org')

  settings = settings_module.load_settings()

  assert settings.server.public_url == 'https://dav.example.org'
  assert settings.server.debug is False


@pytest.mark.parametrize('key', ['not base64 !', 'QUFBQQ==', ''])
def test_master_key_must_be_32_bytes_of_base64(key: str) -> None:
  with pytest.raises(pydantic.ValidationError, match='master_key'):
    settings_module.SecuritySettings(master_key=key)


def test_master_key_from_environment(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
  from backend.security import secretbox  # noqa: PLC0415

  key = secretbox.generate_key()
  monkeypatch.setattr(settings_module, 'CONFIG_PATH', tmp_path / 'absent.yaml')
  monkeypatch.setenv('HORAE_SECURITY__MASTER_KEY', key)

  settings = settings_module.load_settings()

  assert settings.security.master_key_bytes() == base64.urlsafe_b64decode(key)
  assert key not in repr(settings)  # SecretStr: never printed


def test_environment_overrides_file(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
  config = tmp_path / 'config.yaml'
  config.write_text('server:\n  debug: false\n  trusted_proxies: [10.0.0.1]\n')
  monkeypatch.setenv('HORAE_SERVER__DEBUG', 'true')

  settings = settings_module.load_settings(config)

  assert settings.server.debug is True
  assert settings.server.trusted_proxies == ('10.0.0.1',)  # untouched keys keep their file values


def test_overrides_win_over_environment(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
  config = tmp_path / 'config.yaml'
  config.write_text('')
  monkeypatch.setenv('HORAE_SERVER__DEBUG', 'true')

  settings = settings_module.load_settings(config, server={'debug': False})

  assert settings.server.debug is False


def test_missing_config_file_is_an_error(tmp_path: pathlib.Path) -> None:
  with pytest.raises(FileNotFoundError, match='not found'):
    settings_module.load_settings(tmp_path / 'missing.yaml')


def test_settings_are_immutable() -> None:
  settings = settings_module.Settings()

  with pytest.raises(pydantic.ValidationError):
    settings.server = settings_module.ServerSettings(debug=True)  # ty: ignore[invalid-assignment]  # the point of the test


@pytest.mark.parametrize('value', ['http://a.example, http://b.example', '["http://a.example","http://b.example"]'])
def test_list_settings_from_the_environment(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, value: str) -> None:
  # comma-separated values need no quoting, so they work in every env-file format (sh, docker compose, podman)
  monkeypatch.setattr(settings_module, 'CONFIG_PATH', tmp_path / 'absent.yaml')
  monkeypatch.setenv('HORAE_SERVER__ALLOWED_ORIGINS', value)

  settings = settings_module.load_settings()

  assert settings.server.allowed_origins == ('http://a.example', 'http://b.example')


def test_list_settings_from_the_file_stay_lists(tmp_path: pathlib.Path) -> None:
  config = tmp_path / 'config.yaml'
  config.write_text('server:\n  trusted_proxies: [10.0.0.1, 10.0.0.2]\n')

  assert settings_module.load_settings(config).server.trusted_proxies == ('10.0.0.1', '10.0.0.2')


@pytest.mark.parametrize('url', ['mysql://u@h/db', 'oracle://h/db', 'not a url'])
def test_only_sqlite_and_postgresql(url: str) -> None:
  with pytest.raises(pydantic.ValidationError, match=r'sqlite:// or postgresql://'):
    settings_module.DatabaseSettings(url=url)


def test_sqlite_with_driver_resolves_relative_path() -> None:
  settings = settings_module.Settings.model_validate({'database': {'url': 'sqlite+aiosqlite:///rel/x.db'}})

  assert settings.database.url == f'sqlite+aiosqlite:///{BASE_PATH / "rel/x.db"}'


def test_the_sample_names_every_setting_with_its_default() -> None:
  # settings whose sample value is an example (hosts, single sign-on) or is left out on purpose
  examples = {
    'server': {'public_url', 'allowed_origins'},
    'webauthn': {'rp_id', 'origins'},
    'oidc': {'issuer', 'client_id', 'redirect_uri'},
  }
  unnamed = {'oidc': {'success_redirect', 'error_redirect', 'allowed_algorithms'}, 'ui': {'dist_path'}}
  sample = settings_module.load_settings(BASE_PATH / 'config.yaml_sample')
  defaults = settings_module.Settings()

  for section in settings_module.Settings.model_fields:
    given, default = getattr(sample, section), getattr(defaults, section)
    names = set(type(given).model_fields)
    assert names - given.model_fields_set == unnamed.get(section, set()), section
    assert {name for name in names if getattr(given, name) != getattr(default, name)} == examples.get(section, set()), section


def test_default_paths_do_not_depend_on_the_working_directory() -> None:
  settings = settings_module.Settings()

  assert settings.storage.path == BASE_PATH / 'data'
  assert settings.ui.dist_path == BASE_PATH / 'frontend' / 'dist'
