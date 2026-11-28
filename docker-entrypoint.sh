#!/bin/sh
set -eu

# The state directory is a bind mount, so initialize migrations and baseline
# policy on every start. prepare_database handles both fresh DBs and older
# init_db-created DBs that have no alembic_version row.
mkdir -p "${COS_STATE_DIR:-/app/state}"/{messages,results,briefings,memory}
python -m cos.bootstrap
cos init

exec "$@"
