#!/usr/bin/env bash
# Local development: load the OSV advisories (`pythia osv refresh`) into the database of ./config.yaml, as
# debug_backend.sh uses it; the cache page, the Dependencies tab and the upstream page show advisories afterwards.
#   ./debug_osv.sh                  download the PyPI export from osv.dev (about 40 MB) and replace the stored advisories
#   ./debug_osv.sh --file all.zip   import an export downloaded before (no network)
# In production a timer runs the same command every 4 hours (deploy/systemd/pythia-osv-refresh.timer).
set -euo pipefail
cd "$(dirname "$0")"

if [[ ! -f config.yaml ]]; then
  echo "config.yaml is missing: copy config.yaml_sample and set security.master_key (uv run pythia master-key generate)" >&2
  exit 1
fi

uv sync --quiet
uv run alembic upgrade head
exec uv run pythia osv refresh "$@"
