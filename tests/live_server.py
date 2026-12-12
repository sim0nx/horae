"""A real horae (`scripts/serve.sh`, two workers) with an empty database and two accounts, for end-to-end tests.

As a program it runs a command against such a server, for tools that are not Python tests:

  uv run python -m tests.live_server -- sh -c 'curl -u "$HORAE_USER:$HORAE_PASSWORD" "$HORAE_URL/dav/"'
"""

import asyncio
import contextlib
import dataclasses
import os
import pathlib
import signal
import socket
import subprocess  # starts the project's own server
import sys
import tempfile
import time
from collections.abc import Generator

import httpx2

from backend.auth.principal import Principal
from backend.db.engine import Database
from backend.paths import BASE_PATH
from backend.security import secretbox
from backend.services import api_keys, users
from backend.settings import ApiKeySettings

START_SECONDS = 60
NAMES = ('alice', 'bob')


@dataclasses.dataclass(frozen=True, slots=True)
class LiveServer:
  """A running server.

  Attributes:
    url: Its base URL, without a trailing slash.
    passwords: An app password per account name.
  """

  url: str
  passwords: dict[str, str]

  @staticmethod
  def email(name: str) -> str:
    return f'{name}@example.org'


def _free_port() -> int:
  with socket.socket() as probe:
    probe.bind(('127.0.0.1', 0))
    return int(probe.getsockname()[1])


async def _create_accounts(database_url: str) -> dict[str, str]:
  database = Database(database_url)
  passwords = {}
  try:
    async with database.session() as session:
      role = await users.get_role_by_name(session, 'user')
      for name in NAMES:
        user = await users.create_user(session, None, email=LiveServer.email(name), full_name=name.title(), password=None, role_ids=[role.id])
        principal = Principal.for_user(user.id, user.email, user.global_permissions)
        _, passwords[name] = await api_keys.create_for_user(
          session, principal, user, name='e2e', expires_in_days=1, permissions=None, settings=ApiKeySettings()
        )
      await session.commit()
  finally:
    await database.dispose()
  return passwords


def _wait_until_ready(process: subprocess.Popen[bytes], url: str, log: pathlib.Path) -> None:
  deadline = time.monotonic() + START_SECONDS
  while time.monotonic() < deadline and process.poll() is None:
    with contextlib.suppress(httpx2.TransportError):
      if httpx2.get(f'{url}/healthz').status_code == 200:
        return
    time.sleep(0.2)
  raise RuntimeError(f'the server did not start:\n{log.read_text()}')


@contextlib.contextmanager
def live_server(folder: pathlib.Path, database_url: str | None = None) -> Generator[LiveServer]:
  """Run a server.

  Args:
    folder: For the database, if it is SQLite, and the log (`server.log`).
    database_url: An empty database, emptied again at the end; default: a SQLite file in `folder`.

  Yields:
    The running server.
  """
  given = database_url is not None
  database_url = database_url or f'sqlite:///{folder / "horae.db"}'
  port = _free_port()
  url = f'http://127.0.0.1:{port}'
  environment = {key: value for key, value in os.environ.items() if not key.startswith('HORAE_')} | {
    'HORAE_CONFIG_FILE': 'none',
    'HORAE_DATABASE__URL': database_url,
    'HORAE_STORAGE__PATH': str(folder),
    'HORAE_SECURITY__MASTER_KEY': secretbox.generate_key(),
    'HORAE_SERVER__PUBLIC_URL': url,
    'HORAE_SERVER__WORKERS': '2',
    'HORAE_VENV': sys.prefix,
  }
  log = folder / 'server.log'
  with log.open('wb') as output:
    command = [str(BASE_PATH / 'scripts' / 'serve.sh'), '--host', '127.0.0.1', '--port', str(port)]
    process = subprocess.Popen(command, env=environment, stdout=output, stderr=subprocess.STDOUT)  # noqa: S603  # fixed command
    try:
      _wait_until_ready(process, url, log)
      yield LiveServer(url, asyncio.run(_create_accounts(database_url)))
    finally:
      process.send_signal(signal.SIGTERM)
      process.wait(timeout=30)
      if given:  # leave it as empty as it was, for the next run
        subprocess.run([f'{sys.prefix}/bin/alembic', 'downgrade', 'base'], env=environment, cwd=BASE_PATH, stdout=output, stderr=output, check=True)  # noqa: S603  # fixed command


def main(command: list[str]) -> int:
  """Run a command with HORAE_URL, HORAE_USER and HORAE_PASSWORD of a fresh server (HORAE_TEST_DATABASE_URL: its database).

  Args:
    command: The command and its arguments.

  Returns:
    Its exit status, or 1 if the server logged an internal error.
  """
  with tempfile.TemporaryDirectory() as name:
    folder = pathlib.Path(name)
    with live_server(folder, os.environ.get('HORAE_TEST_DATABASE_URL') or None) as server:
      login = {'HORAE_URL': server.url, 'HORAE_USER': server.email('alice'), 'HORAE_PASSWORD': server.passwords['alice']}
      status = subprocess.run(command, env=os.environ | login, check=False).returncode  # noqa: S603  # the caller's own command
    log = (folder / 'server.log').read_text()
  if 'Traceback' in log:
    print(log, file=sys.stderr)
    return 1
  return status


if __name__ == '__main__':
  sys.exit(main(sys.argv[2:] if sys.argv[1:2] == ['--'] else sys.argv[1:]))
