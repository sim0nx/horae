#!/usr/bin/env bash
# Local development: the web UI with hot reload on http://localhost:5173; API, index and file requests are proxied
# to the backend on http://127.0.0.1:8000 (start ./debug_backend.sh first). Installs Node and the packages if missing.
set -euo pipefail
cd "$(dirname "$0")/frontend"

if [[ ! -x node_venv/bin/npm ]]; then
  scripts/setup-node.sh
fi
if [[ ! -d node_modules ]]; then
  scripts/npm.sh ci
fi

exec scripts/npm.sh run dev -- --host localhost --port 5173 --strictPort
