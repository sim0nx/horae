#!/usr/bin/env bash
# Local development: the backend with auto-reload on http://127.0.0.1:8000, using ./config.yaml (gitignored).
# Applies pending migrations first. Port: PORT=8001 ./debug_backend.sh
# First run only, create an admin (prints a one-time password, changed at the first sign-in):
#   uv run --frozen horae create-admin --email you@example.org --full-name "Your Name"
set -euo pipefail
cd "$(dirname "$0")"

# the web UI of debug_frontend.sh (http://localhost:5173, proxied) and the backend itself may sign in; this overrides
# server.allowed_origins of config.yaml for this run (set HORAE_SERVER__ALLOWED_ORIGINS yourself to change it)
port="${PORT:-8000}"
export HORAE_SERVER__ALLOWED_ORIGINS="${HORAE_SERVER__ALLOWED_ORIGINS:-http://localhost:5173,http://127.0.0.1:${port},http://localhost:${port}}"

if [[ ! -f config.yaml ]]; then
  echo "config.yaml is missing: copy config.yaml_sample and set security.master_key (uv run --frozen horae master-key generate)" >&2
  exit 1
fi

# --frozen: never rewrite uv.lock; with UV_DEFAULT_INDEX set, uv would replace every address in it with that of the mirror
uv sync --frozen --quiet
uv run --frozen alembic upgrade head

exec uv run --frozen granian --interface asgi --loop uvloop \
  --host 127.0.0.1 --port "$port" \
  --reload --reload-paths backend --log-level debug --access-log \
  backend.asgi:app
