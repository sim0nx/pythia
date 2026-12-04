#!/usr/bin/env bash
# Local development: the backend with auto-reload on http://127.0.0.1:8000, using ./config.yaml (gitignored).
# Applies pending migrations first. Port: PORT=8001 ./debug_backend.sh
# First run only, create an admin: uv run pythia create-admin --email you@example.org --full-name "Your Name"
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -f config.yaml ]]; then
  echo "config.yaml is missing: copy config.yaml_sample and set security.master_key (uv run pythia master-key generate)" >&2
  exit 1
fi

uv sync --quiet
uv run alembic upgrade head

exec uv run granian --interface asgi --loop uvloop \
  --host 127.0.0.1 --port "${PORT:-8000}" \
  --reload --reload-paths backend --log-level debug --access-log \
  backend.asgi:app
