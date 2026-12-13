"""`python -m tools.davical_import`: take over a DAViCal installation; run it in the project folder (docs/davical.md)."""

import argparse
import asyncio
import os
import pathlib
import sys
from collections.abc import Sequence

from backend.api.problems import Problem
from backend.dav.errors import DavError
from backend.db.engine import Database
from backend.settings import get_settings
from tools.davical_import.convert import Conversion, Options
from tools.davical_import.source import SourceError, open_database


async def _run(args: argparse.Namespace, url: str) -> int:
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
  except (SourceError, Problem, OSError, DavError) as exc:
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


def build_parser() -> argparse.ArgumentParser:
  """The options.

  Returns:
    The parser.
  """
  parser = argparse.ArgumentParser(
    prog='python -m tools.davical_import',
    description='Take over users, groups, calendars, address books and sharing from DAViCal (a trial run without --apply).',
  )
  parser.add_argument('--source', help='postgresql://user@host/davical; with a password better in HORAE_DAVICAL_URL or ~/.pgpass')
  parser.add_argument('--apply', action='store_true', help='import; otherwise everything is tried and undone, to show the report')
  parser.add_argument('--email-domain', default='', metavar='DOMAIN', help='address <username>@DOMAIN for accounts without a valid one')
  parser.add_argument('--admins', action='store_true', help='administrators of DAViCal become administrators')
  parser.add_argument('--passwords', type=pathlib.Path, metavar='FILE', help='write a one-time password for every new user to a new CSV file (with --apply)')
  parser.add_argument('--rejected', type=pathlib.Path, metavar='FOLDER', help='store entries that cannot be imported as files')
  return parser


def main(argv: Sequence[str] | None = None) -> int:
  """Run the import.

  Args:
    argv: Arguments; defaults to those of the process.

  Returns:
    The exit status.
  """
  args = build_parser().parse_args(argv)
  url = args.source or os.environ.get('HORAE_DAVICAL_URL', '')
  if not url:
    print('error: name the DAViCal database with --source or HORAE_DAVICAL_URL', file=sys.stderr)
    return 1
  return asyncio.run(_run(args, url))


if __name__ == '__main__':
  sys.exit(main())
