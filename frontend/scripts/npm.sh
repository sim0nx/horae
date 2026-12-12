#!/usr/bin/env bash
# Run npm from frontend/node_venv inside frontend/ (used by prek hooks and CI).
set -euo pipefail
frontend="$(cd "$(dirname "$0")/.." && pwd)"
if [[ ! -x "$frontend/node_venv/bin/npm" ]]; then
  echo "Node is not installed; run frontend/scripts/setup-node.sh" >&2
  exit 1
fi
export PATH="$frontend/node_venv/bin:$PATH"
cd "$frontend"
exec npm "$@"
