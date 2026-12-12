#!/usr/bin/env bash
# Start horae: bring the database to the current schema, then run granian. Extra arguments go to granian, e.g.
#   scripts/serve.sh --uds /run/horae/socket --uds-permissions 0660
#   scripts/serve.sh --host 127.0.0.1 --port 8000 --reload          (development)
# Runs from the project folder with its virtual environment (.venv), or with HORAE_VENV pointing at another one.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
venv="${HORAE_VENV:-$root/.venv}"
cd "$root"

# a failed migration stops the start; nothing serves an outdated schema
"$venv/bin/alembic" upgrade head

# worker processes from server.workers (config.yaml / HORAE_SERVER__WORKERS, default 4); a --workers argument wins
workers="$("$venv/bin/python" -c 'from backend.settings import load_settings; print(load_settings().server.workers)')"
exec "$venv/bin/granian" --interface asgi --loop uvloop --access-log --workers "$workers" "$@" backend.asgi:app
