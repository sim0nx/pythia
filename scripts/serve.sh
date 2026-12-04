#!/usr/bin/env bash
# Start pythia: bring the database to the current schema, then run granian. Extra arguments go to granian, e.g.
#   scripts/serve.sh --uds /run/pythia/socket --uds-permissions 0660 --workers 4
#   scripts/serve.sh --host 127.0.0.1 --port 8000 --reload          (development)
# Runs from the project folder with its virtual environment (.venv), or with PYTHIA_VENV pointing at another one.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
venv="${PYTHIA_VENV:-$root/.venv}"
cd "$root"

# a failed migration stops the start; nothing serves an outdated schema
"$venv/bin/alembic" upgrade head

exec "$venv/bin/granian" --interface asgi --loop uvloop --access-log "$@" backend.asgi:app
