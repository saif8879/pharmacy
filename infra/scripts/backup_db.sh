#!/usr/bin/env bash
set -euo pipefail
umask 077

root_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
cd -- "$root_dir"

backup_dir="${BACKUP_DIR:-$root_dir/backups}"
retention_days="${BACKUP_RETENTION_DAYS:-14}"
env_file="${COMPOSE_ENV_FILE:-.env}"
project="${COMPOSE_PROJECT_NAME:-pharmacy-production}"
if [[ ! "$retention_days" =~ ^[1-9][0-9]{0,3}$ ]]; then
  printf '%s\n' 'BACKUP_RETENTION_DAYS must be a positive integer up to 9999.' >&2
  exit 2
fi

mkdir -p -- "$backup_dir"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
temporary="$(mktemp "$backup_dir/.pharmacy-$stamp.XXXXXXXX")"
destination="$backup_dir/pharmacy-$stamp-${temporary##*.}.sql.gz"
trap 'rm -f -- "$temporary"' EXIT

docker compose --env-file "$env_file" -p "$project" -f docker-compose.prod.yml exec -T postgres sh -ec \
  'exec pg_dump --no-owner --no-privileges --username="$POSTGRES_USER" --dbname="$POSTGRES_DB"' \
  | gzip -c > "$temporary"
gzip -t -- "$temporary"
mv -- "$temporary" "$destination"
printf 'Backup saved to %s\n' "$destination"

find "$backup_dir" -maxdepth 1 -type f -name 'pharmacy-????????T??????Z-????????.sql.gz' \
  -mmin "+$((retention_days * 1440 - 1))" -delete

if [[ -n "${BACKUP_S3_URI:-}" ]]; then
  if [[ "$BACKUP_S3_URI" != s3://* ]]; then
    printf '%s\n' 'BACKUP_S3_URI must start with s3://.' >&2
    exit 2
  fi
  aws_args=()
  if [[ -n "${BACKUP_S3_ENDPOINT:-}" ]]; then
    aws_args+=(--endpoint-url "$BACKUP_S3_ENDPOINT")
  fi
  aws "${aws_args[@]}" s3 cp --only-show-errors "$destination" "${BACKUP_S3_URI%/}/${destination##*/}"
fi
