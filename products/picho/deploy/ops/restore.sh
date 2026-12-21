#!/usr/bin/env bash
set -Eeuo pipefail

if [[ $# -ne 1 ]]; then
  echo "Usage: PICHO_RESTORE_CONFIRM=YES $0 /path/to/picho-db-YYYYMMDDTHHMMSSZ.dump" >&2
  exit 2
fi

if [[ "${PICHO_RESTORE_CONFIRM:-}" != "YES" ]]; then
  echo "Restore is destructive. Set PICHO_RESTORE_CONFIRM=YES after confirming the target database." >&2
  exit 2
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
"$SCRIPT_DIR/verify-backup.sh" "$1"
backup="$(realpath -e -- "$1")"
DEPLOY_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
COMPOSE=(docker compose --project-directory "$DEPLOY_DIR" -f "$DEPLOY_DIR/compose.yaml")

echo "Stopping API and deployment workers before database restore."
"${COMPOSE[@]}" stop api artifact-worker static-publisher

if ! "${COMPOSE[@]}" exec -T db pg_restore --clean --if-exists --no-owner --no-acl --single-transaction \
  --exit-on-error -U picho -d picho < "$backup"; then
  echo "Restore failed. Application services remain stopped; inspect PostgreSQL before restarting." >&2
  exit 1
fi

echo "Starting Picho services after database restore."
"${COMPOSE[@]}" up -d
"${COMPOSE[@]}" ps
