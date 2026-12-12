"""Checks a running horae with caldav-server-tester and compares the result with the list below.

  uv run python -m tests.conformance

The tool is AGPL-3.0: it is run as a separate program in an environment of its own (uvx), never imported or copied.
"""

import json
import os
import pathlib
import subprocess
import sys
import tempfile
from typing import Any

from tests.live_server import LiveServer, live_server

TOOL = 'caldav-server-tester==1.8.0'
# why a feature may be reported as anything but fully supported
NOT_PROBED = 'not probed by the tool in this set-up'
MALFORMED = 'the client sends a search without DAV:property-search and properties outside DAV:prop (RFC 3744 §9.4)'
EXPECTED: dict[str, str] = {
  'calendar-color.name': 'colours are #RRGGBB or #RRGGBBAA, as Apple defined the property, not CSS names',
  'multiget.limit': NOT_PROBED,
  'principal-search': MALFORMED,
  'principal-search.by-name': MALFORMED,
  'principal-search.list-all': MALFORMED,
  'propfind.limit': NOT_PROBED,
  'scheduling.schedule-tag.stable-partstat': 'the tag MUST change when the attendee changes the object directly (RFC 6638 §3.2.10, attendee rule 3)',
  'search.limit': NOT_PROBED,
  'search.text.comp-type-optional': 'a prop-filter on VCALENDAR looks at the properties of VCALENDAR (RFC 4791 §9.7.1)',
  'url.encode-at.identity': 'the server takes @ and %40 for the same name: it alone defines its paths (RFC 3986 §3.3)',
  'url.encode-at.literal.principal': NOT_PROBED,
  'well-known': NOT_PROBED + '; see test_discovery_from_the_host_name',
}


def _configuration(server: LiveServer) -> str:
  sections = {
    section: {'caldav_url': f'{server.url}/dav/', 'caldav_username': server.email(name), 'caldav_password': server.passwords[name]}
    for section, name in (('default', 'alice'), ('second', 'bob'))
  }
  return json.dumps(sections)


def _features(folder: pathlib.Path) -> dict[str, dict[str, Any]]:
  with live_server(folder, os.environ.get('HORAE_TEST_DATABASE_URL') or None) as server:
    config = folder / 'caldav.json'
    config.write_text(_configuration(server))
    config.chmod(0o600)
    command = [
      'uvx',
      '--from',
      TOOL,
      '--with',
      'vobject',
      'caldav-server-tester',
      '--format',
      'json',
      '--config-section',
      'default',
      '--config-section',
      'second',
    ]
    result = subprocess.run(command, env=os.environ | {'CALDAV_CONFIG_FILE': str(config)}, capture_output=True, text=True, check=False)  # noqa: S603  # fixed command
  if result.returncode or '{' not in result.stdout:
    raise RuntimeError(f'{TOOL} failed:\n{result.stderr}')
  features: dict[str, dict[str, Any]] = json.loads(result.stdout[result.stdout.index('{') :])['features']
  return features


def main() -> int:
  """Run the check.

  Returns:
    1 if a feature is less than fully supported without being listed, if a listed one is, or if the server failed.
  """
  with tempfile.TemporaryDirectory() as name:
    folder = pathlib.Path(name)
    features = _features(folder)
    log = (folder / 'server.log').read_text()
  deviations = {key: value for key, value in features.items() if value.get('support') != 'full'}
  for key, value in sorted(deviations.items()):
    print(f'{key}: {value.get("support")} - {EXPECTED.get(key) or "NOT EXPECTED: " + str(value.get("behaviour", ""))}')
  gone = sorted(set(EXPECTED) - set(deviations))
  for key in gone:
    print(f'{key}: fully supported now, remove it from EXPECTED')
  if 'Traceback' in log:
    print(log)
  print(f'{len(features) - len(deviations)} of {len(features)} reported features fully supported')
  return int(bool(set(deviations) - set(EXPECTED)) or bool(gone) or 'Traceback' in log)


if __name__ == '__main__':
  sys.exit(main())
