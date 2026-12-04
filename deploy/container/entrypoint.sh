#!/bin/sh
# Container entrypoint: before the server (granian) starts, bring the database to the current schema; a failed
# migration stops the start. Other commands (pythia prune, pythia retention, ...; D66) run as they are: they expect
# the schema the running server already migrated to. The application refuses to start without security.master_key.
set -eu

umask 0027
if [ "${1:-}" = granian ]; then
  alembic upgrade head
fi

exec "$@"
