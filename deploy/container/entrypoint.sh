#!/bin/sh
# Container entrypoint: before the server (granian) starts, bring the database to the current schema; a failed migration
# stops the start. Other commands (horae prune, horae create-admin) run as they are.
set -eu

umask 0027
if [ "${1:-}" = granian ]; then
  alembic upgrade head
  # worker processes from server.workers (HORAE_SERVER__WORKERS); a --workers argument in the command wins
  workers="$(python -c 'from backend.settings import load_settings; print(load_settings().server.workers)')"
  shift
  exec granian --workers "$workers" "$@"
fi

exec "$@"
