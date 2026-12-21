#!/usr/bin/env bash
set -Eeuo pipefail

OPS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
for script in backup.sh verify-backup.sh restore.sh full-backup.sh full-restore.sh preflight.sh beta-smoke.sh; do
  bash -n "$OPS_DIR/$script"
done

expect_status() {
  local expected="$1"
  shift
  local actual=0
  "$@" >/dev/null 2>&1 || actual=$?
  if [[ "$actual" -ne "$expected" ]]; then
    echo "Expected exit $expected, got $actual: $*" >&2
    exit 1
  fi
}

expect_status 2 bash "$OPS_DIR/verify-backup.sh"
expect_status 2 bash "$OPS_DIR/restore.sh"

temporary="$(mktemp)"
trap 'rm -f "$temporary"' EXIT
expect_status 2 env -u PICHO_RESTORE_CONFIRM bash "$OPS_DIR/restore.sh" "$temporary"
expect_status 2 env PICHO_BACKUP_RETENTION_DAYS=0 bash "$OPS_DIR/backup.sh"
expect_status 2 env PICHO_ENV_FILE=/missing/picho.env bash "$OPS_DIR/preflight.sh"
expect_status 2 bash "$OPS_DIR/beta-smoke.sh"
expect_status 2 env -u RESTIC_REPOSITORY -u RESTIC_PASSWORD_FILE bash "$OPS_DIR/full-backup.sh"
expect_status 2 env -u RESTIC_REPOSITORY -u RESTIC_PASSWORD_FILE bash "$OPS_DIR/full-restore.sh" latest
expect_status 2 env RESTIC_REPOSITORY=unused RESTIC_PASSWORD_FILE=/missing PICHO_FULL_RESTORE_CONFIRM=YES bash "$OPS_DIR/full-restore.sh" latest
expect_status 2 env RESTIC_REPOSITORY=unused RESTIC_PASSWORD_FILE=/missing bash "$OPS_DIR/full-backup.sh"
expect_status 2 env -u RESTIC_REPOSITORY -u RESTIC_PASSWORD_FILE bash "$OPS_DIR/full-backup.sh"
expect_status 2 env -u RESTIC_REPOSITORY -u RESTIC_PASSWORD_FILE bash "$OPS_DIR/full-restore.sh" latest
expect_status 2 env RESTIC_REPOSITORY=unused RESTIC_PASSWORD_FILE=/missing PICHO_FULL_RESTORE_CONFIRM=YES bash "$OPS_DIR/full-restore.sh" latest

echo "Picho backup/restore script syntax and safety-gate tests passed."
