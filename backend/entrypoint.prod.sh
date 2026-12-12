#!/bin/sh
set -eu

alembic upgrade head
exec gunicorn 'app.main:create_app()' \
  --bind 0.0.0.0:8000 \
  --worker-class uvicorn.workers.UvicornWorker \
  --workers "${WEB_CONCURRENCY:-2}" \
  --timeout 120 \
  --graceful-timeout 30 \
  --no-control-socket \
  "$@"
