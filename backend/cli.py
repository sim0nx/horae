"""Command line interface: `horae <command>`."""

import argparse
import asyncio
import os
import pathlib
import secrets
import sys
from collections.abc import Sequence

from backend import __version__
from backend.security import secretbox


def _master_key_generate(_args: argparse.Namespace) -> int:
  # only the key on stdout, so it can be captured; where it goes (config.yaml or the environment) is the admin's choice
  print(secretbox.generate_key())
  print('set it as security.master_key in config.yaml or as HORAE_SECURITY__MASTER_KEY; keep a backup', file=sys.stderr)
  return 0


def _one_time_password(args: argparse.Namespace) -> str | None:
  """The initial admin's one-time password: from stdin with --password-stdin, else generated.

  Args:
    args: Parsed arguments of `create-admin`.

  Returns:
    The password, or None for an empty line on stdin.
  """
  if not args.password_stdin:
    return secrets.token_urlsafe(18)  # 24 characters; printed once, changed at the first sign-in
  password = str(sys.stdin.readline()).rstrip('\n')  # sys.stdin is typed loosely
  if not password.strip():
    print('error: empty password', file=sys.stderr)
    return None
  return password


async def _create_admin_async(email: str, full_name: str, password: str, *, show_password: bool) -> int:
  from backend.api.problems import Problem
  from backend.auth.permissions import BuiltinRole
  from backend.db.engine import Database
  from backend.services import users as user_service
  from backend.settings import get_settings

  settings = get_settings()
  database = Database(settings.database.url)
  try:
    async with database.session() as session:
      admin_role = await user_service.builtin_role(session, BuiltinRole.ADMIN)
      user = await user_service.create_user(
        session,
        None,
        email=email,
        full_name=full_name,
        password=password,
        role_ids=[admin_role.id],
        must_change_password=True,
        check_policy=False,
        dav=settings.dav,
      )
      await session.commit()
  except Problem as exc:
    print(f'error: {exc}', file=sys.stderr)
    return 1
  finally:
    await database.dispose()
  print(f'created admin {user.email} ({user.id})')
  if show_password:
    print(f'one-time password: {password}')
  print('sign in with it in the web UI and choose a new password (required at the first sign-in)', file=sys.stderr)
  return 0


def _create_admin(args: argparse.Namespace) -> int:
  password = _one_time_password(args)
  if password is None:
    return 1
  return asyncio.run(_create_admin_async(args.email, args.full_name, password, show_password=not args.password_stdin))


async def _prune_async() -> int:
  from backend.db.engine import Database
  from backend.services import audit, housekeeping, items
  from backend.settings import get_settings

  settings = get_settings()
  database = Database(settings.database.url)
  try:
    async with database.session() as session:
      counts = {
        'audit_event': await audit.prune(session, settings.prune.audit_days),
        'tombstone': await items.prune_tombstones(session, settings.dav.sync_history_days),
        **await housekeeping.prune_auth_state(session),
        **await housekeeping.prune_dav_state(session),
      }
      await session.commit()
  finally:
    await database.dispose()
  print(', '.join(f'{name}: {count}' for name, count in counts.items()))
  return 0


def _prune(_args: argparse.Namespace) -> int:
  return asyncio.run(_prune_async())


async def _import_davical_async(args: argparse.Namespace, url: str) -> int:
  from backend.api.problems import Problem
  from backend.davical.convert import Conversion, Options
  from backend.davical.source import SourceError, open_database
  from backend.db.engine import Database
  from backend.settings import get_settings

  settings = get_settings()
  options = Options(args.email_domain, args.admins, args.passwords if args.apply else None, args.rejected)
  database = Database(settings.database.url)
  try:
    async with open_database(url) as davical, database.session() as session:
      report = await Conversion(session, davical, await davical.read(), settings.dav, options).run()
      if args.apply and not report.errors:
        await session.commit()
      else:
        await session.rollback()
  except (SourceError, Problem, OSError) as exc:
    print(f'error: {exc}; nothing was changed', file=sys.stderr)
    return 1
  finally:
    await database.dispose()
  print(report.text())
  if report.errors:
    print('\nnothing was changed', file=sys.stderr)
    return 1
  print('\nimported' if args.apply else '\nthis was a trial run, nothing was changed; add --apply to import', file=sys.stderr)
  return 0


def _import_davical(args: argparse.Namespace) -> int:
  url = args.source or os.environ.get('HORAE_DAVICAL_URL', '')
  if not url:
    print('error: name the DAViCal database with --source or HORAE_DAVICAL_URL', file=sys.stderr)
    return 1
  return asyncio.run(_import_davical_async(args, url))


def build_parser() -> argparse.ArgumentParser:
  """Argument parser with all sub-commands.

  Returns:
    The top-level parser.
  """
  parser = argparse.ArgumentParser(prog='horae', description='CalDAV and CardDAV server.')
  parser.add_argument('--version', action='version', version=f'%(prog)s {__version__}')
  commands = parser.add_subparsers(dest='command', required=True)

  master_key = commands.add_parser('master-key', help='master key for secrets at rest').add_subparsers(dest='master_key_command', required=True)
  generate = master_key.add_parser('generate', help='print a new master key (for security.master_key)')
  generate.set_defaults(func=_master_key_generate)

  create_admin = commands.add_parser(
    'create-admin', help='create a user with the admin role and print a generated one-time password (no default credentials exist)'
  )
  create_admin.add_argument('--email', required=True)
  create_admin.add_argument('--full-name', required=True)
  create_admin.add_argument(
    '--password-stdin', action='store_true', help='take the one-time password from the first line of stdin instead of generating one (scripts)'
  )
  create_admin.set_defaults(func=_create_admin)

  prune = commands.add_parser('prune', help='delete old audit events and sync history, expired sessions and locks (run by a timer)')
  prune.set_defaults(func=_prune)

  davical = commands.add_parser(
    'import-davical', help='take over users, groups, calendars, address books and sharing from DAViCal (a trial run without --apply)'
  )
  davical.add_argument('--source', help='postgresql://user@host/davical; with a password better in HORAE_DAVICAL_URL or ~/.pgpass')
  davical.add_argument('--apply', action='store_true', help='import; otherwise everything is tried and undone, to show the report')
  davical.add_argument('--email-domain', default='', metavar='DOMAIN', help='address <username>@DOMAIN for accounts without a valid one')
  davical.add_argument('--admins', action='store_true', help='administrators of DAViCal become administrators')
  davical.add_argument('--passwords', type=pathlib.Path, metavar='FILE', help='write a one-time password for every new user to a new CSV file (with --apply)')
  davical.add_argument('--rejected', type=pathlib.Path, metavar='FOLDER', help='store entries that cannot be imported as files')
  davical.set_defaults(func=_import_davical)

  return parser


def main(argv: Sequence[str] | None = None) -> int:
  """Run the CLI.

  Args:
    argv: Arguments without the program name; defaults to `sys.argv[1:]`.

  Returns:
    The process exit code.
  """
  args = build_parser().parse_args(argv)
  return int(args.func(args))


if __name__ == '__main__':
  sys.exit(main())
