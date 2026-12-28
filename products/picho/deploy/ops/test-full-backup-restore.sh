#!/usr/bin/env bash
set -Eeuo pipefail

OPS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEPLOY_DIR="$(cd "$OPS_DIR/.." && pwd)"
FIXTURE="$DEPLOY_DIR/ops/tests/full-backup-compose.yaml"
TEST_ROOT="$(mktemp -d "${RUNNER_TEMP:-/tmp}/picho-full-backup-ci.XXXXXX")"
PROJECT="picho-full-backup-ci-${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}"
COMPOSE=(docker compose --project-name "$PROJECT" --project-directory "$TEST_ROOT" -f "$FIXTURE")

cleanup() {
  "${COMPOSE[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || true
  rm -rf -- "$TEST_ROOT"
}
trap cleanup EXIT

command -v docker >/dev/null
command -v restic >/dev/null
mkdir -p "$TEST_ROOT/project" "$TEST_ROOT/restore-tmp"
printf '%s\n' 'ci-only-restic-password' > "$TEST_ROOT/restic-password"
chmod 600 "$TEST_ROOT/restic-password"

export RESTIC_REPOSITORY="$TEST_ROOT/restic-repository"
export RESTIC_PASSWORD_FILE="$TEST_ROOT/restic-password"
export PICHO_FULL_BACKUP_STAGING_DIR="$TEST_ROOT/staging"
export PICHO_FULL_BACKUP_COMPOSE_FILE="$FIXTURE"
export PICHO_FULL_BACKUP_PROJECT_NAME="$PROJECT"
export PICHO_FULL_BACKUP_PROJECT_DIR="$TEST_ROOT/project"
export PICHO_FULL_BACKUP_LOCK_FILE="$TEST_ROOT/full-platform.lock"
export PICHO_FULL_RESTORE_TMPDIR="$TEST_ROOT/restore-tmp"
export RESTIC_CACHE_DIR="$TEST_ROOT/restic-cache"

restic init
"${COMPOSE[@]}" up -d
for attempt in $(seq 1 60); do
  if "${COMPOSE[@]}" exec -T db pg_isready -U picho -d picho >/dev/null 2>&1; then
    break
  fi
  if [[ "$attempt" -eq 60 ]]; then
    echo "Disposable PostgreSQL did not become ready." >&2
    exit 1
  fi
  sleep 2
done

"${COMPOSE[@]}" exec -T db psql -v ON_ERROR_STOP=1 -U picho -d picho \
  -c 'CREATE TABLE restore_probe (value text PRIMARY KEY)' \
  -c "INSERT INTO restore_probe VALUES ('before-backup')"
"${COMPOSE[@]}" exec -T api sh -c "printf 'artifact-before-backup' > /var/lib/picho/artifacts/probe.txt"
"${COMPOSE[@]}" exec -T static-publisher sh -c "printf 'release-before-backup' > /var/lib/picho/releases/probe.txt"
"${COMPOSE[@]}" exec -T caddy sh -c "printf 'caddy-data-before-backup' > /data/probe.txt; printf 'caddy-config-before-backup' > /config/probe.txt"

bash "$OPS_DIR/full-backup.sh"

"${COMPOSE[@]}" exec -T db psql -v ON_ERROR_STOP=1 -U picho -d picho \
  -c "UPDATE restore_probe SET value='after-backup'"
"${COMPOSE[@]}" exec -T api sh -c "printf 'artifact-after-backup' > /var/lib/picho/artifacts/probe.txt"
"${COMPOSE[@]}" exec -T static-publisher sh -c "printf 'release-after-backup' > /var/lib/picho/releases/probe.txt"
"${COMPOSE[@]}" exec -T caddy sh -c "printf 'caddy-data-after-backup' > /data/probe.txt; printf 'caddy-config-after-backup' > /config/probe.txt"

PICHO_FULL_RESTORE_CONFIRM=YES bash "$OPS_DIR/full-restore.sh" latest

# The restore restarts PostgreSQL asynchronously with the application stack.
# pg_isready can report socket readiness while recovery/startup is still in
# progress, so require a successful SQL round-trip before checking restored data.
database_ready=false
for attempt in $(seq 1 60); do
  if "${COMPOSE[@]}" exec -T db psql -v ON_ERROR_STOP=1 -At -U picho -d picho -c 'SELECT 1' >/dev/null 2>&1; then
    database_ready=true
    break
  fi
  sleep 2
done
if [[ "$database_ready" != true ]]; then
  echo "Restored disposable PostgreSQL did not accept SQL queries within 120 seconds." >&2
  "${COMPOSE[@]}" logs --no-color db >&2 || true
  exit 1
fi

db_value="$("${COMPOSE[@]}" exec -T db psql -At -U picho -d picho -c 'SELECT value FROM restore_probe')"
[[ "$db_value" == "before-backup" ]]
[[ "$("${COMPOSE[@]}" exec -T api cat /var/lib/picho/artifacts/probe.txt | tr -d '\r')" == "artifact-before-backup" ]]
[[ "$("${COMPOSE[@]}" exec -T static-publisher cat /var/lib/picho/releases/probe.txt | tr -d '\r')" == "release-before-backup" ]]
[[ "$("${COMPOSE[@]}" exec -T caddy cat /data/probe.txt | tr -d '\r')" == "caddy-data-before-backup" ]]
[[ "$("${COMPOSE[@]}" exec -T caddy cat /config/probe.txt | tr -d '\r')" == "caddy-config-before-backup" ]]

restic check
echo "Disposable full-platform backup/restore rehearsal passed: PostgreSQL and all four non-database volumes restored."
