#!/bin/sh
# App image entrypoint: apply database migrations, then exec the command.
# STUDIO_SKIP_MIGRATIONS=1 skips migration (the compose director service
# depends on the API service, which migrates on startup).
set -eu

if [ "${STUDIO_SKIP_MIGRATIONS:-0}" != "1" ]; then
  echo "[entrypoint] alembic upgrade head"
  cd /opt/studio
  alembic upgrade head
fi

exec "$@"
