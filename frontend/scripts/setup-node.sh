#!/usr/bin/env bash
# Install the pinned Node.js (frontend/.node-version) into frontend/node_venv with nodeenv.
set -euo pipefail
frontend="$(cd "$(dirname "$0")/.." && pwd)"
version="$(cat "$frontend/.node-version")"
if [[ -x "$frontend/node_venv/bin/node" ]] && [[ "$("$frontend/node_venv/bin/node" --version)" == "v$version" ]]; then
  echo "Node $version already installed in $frontend/node_venv"
  exit 0
fi
rm -rf "$frontend/node_venv"
uv run --frozen nodeenv --node="$version" --prebuilt "$frontend/node_venv"
