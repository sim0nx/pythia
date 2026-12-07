#!/usr/bin/env bash
# Local development: run the cache analysis (`pythia cache analyse`, D77) against the database and cache of
# ./config.yaml, as debug_backend.sh uses them; the cache page shows the result after a reload.
#   ./debug_analyse.sh              analyse files cached since the last run (each file once), printing what was found
#   ./debug_analyse.sh --again      re-read every cached file once (e.g. after changing the license grouping)
#   WATCH=10 ./debug_analyse.sh     run every 10 seconds like the timer does (Ctrl-C stops); not with --again
# Files appear once a client downloaded them through the backend, e.g.:
#   uv pip install --index-url http://127.0.0.1:8000/simple --target /work/scratch_tmp/pythia/try requests
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -f config.yaml ]]; then
  echo "config.yaml is missing: copy config.yaml_sample and set security.master_key (uv run pythia master-key generate)" >&2
  exit 1
fi

uv sync --quiet
uv run alembic upgrade head

if [[ -n "${WATCH:-}" && " $* " == *" --again "* ]]; then
  echo "WATCH with --again would re-read every cached file on each run: use --again once, without WATCH" >&2
  exit 2
fi

if [[ -z "${WATCH:-}" ]]; then
  exec uv run pythia cache analyse --verbose "$@"
fi
while true; do
  echo "--- $(date '+%H:%M:%S')"
  uv run pythia cache analyse --verbose "$@"
  sleep "$WATCH"
done
