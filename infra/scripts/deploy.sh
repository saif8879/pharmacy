#!/usr/bin/env bash
set -euo pipefail

root_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
cd -- "$root_dir"
env_file="${COMPOSE_ENV_FILE:-.env.prod}"
project="${COMPOSE_PROJECT_NAME:-pharmacy-production}"
timeout="${DEPLOY_WAIT_TIMEOUT:-120}"

if [[ ! -r "$env_file" ]]; then
  printf 'Missing %s. Copy .env.prod.example and fill in the deployment settings.\n' "$env_file" >&2
  exit 2
fi
if [[ "$(git status --porcelain)" ]]; then
  printf '%s\n' 'Deploy from a clean checkout of the intended branch.' >&2
  exit 2
fi
if [[ ! "$timeout" =~ ^[1-9][0-9]*$ ]]; then
  printf '%s\n' 'DEPLOY_WAIT_TIMEOUT must be a positive number of seconds.' >&2
  exit 2
fi

compose() { docker compose --env-file "$env_file" -p "$project" -f docker-compose.prod.yml "$@"; }

# Fast-forward only and deploy the exact revision tracked by this checkout.
git pull --ff-only
if [[ "$(git rev-parse HEAD)" != "$(git rev-parse '@{upstream}')" ]]; then
  printf '%s\n' 'The checkout is ahead of its upstream. Use a checkout at the published revision.' >&2
  exit 2
fi

compose config --quiet
compose build --pull backend frontend
compose up -d --wait --wait-timeout "$timeout" postgres redis typesense
# Alembic serializes migration runners inside the database. Application startup
# checks the revision again before serving traffic.
compose run --rm --no-deps --entrypoint alembic backend upgrade head
compose up -d --no-build --wait --wait-timeout "$timeout"

if [[ -n "${DEPLOY_READY_URL:-}" ]]; then
  ready_url="$DEPLOY_READY_URL"
else
  address="$(compose port proxy 8080)"
  ready_url="http://127.0.0.1:${address##*:}/api/v1/ready"
fi
curl --fail --silent --show-error --retry 5 --retry-connrefused --connect-timeout 3 --max-time 10 "$ready_url"
printf '\nDeployment ready at revision %s.\n' "$(git rev-parse --short HEAD)"
