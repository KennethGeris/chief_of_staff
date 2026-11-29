#!/bin/sh
set -eu

# The state directory is a bind mount, so initialize migrations and baseline
# policy on every start. prepare_database handles both fresh DBs and older
# init_db-created DBs that have no alembic_version row.
STATE_DIR="${COS_STATE_DIR:-/app/state}"
mkdir -p "$STATE_DIR/messages" "$STATE_DIR/results" "$STATE_DIR/briefings" "$STATE_DIR/memory" \
  "$STATE_DIR/evaluation" "$STATE_DIR/proposals" "$STATE_DIR/tool_runs"
python -m cos.bootstrap
cos init

exec "$@"
