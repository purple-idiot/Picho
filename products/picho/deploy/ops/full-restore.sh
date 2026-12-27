#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEPLOY_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
COMPOSE=(docker compose --project-name "${PICHO_FULL_BACKUP_PROJECT_NAME:-picho}" --project-directory "${PICHO_FULL_BACKUP_PROJECT_DIR:-$DEPLOY_DIR}" -f "${PICHO_FULL_BACKUP_COMPOSE_FILE:-$DEPLOY_DIR/compose.yaml}")
STAGING_DIR="${PICHO_FULL_BACKUP_STAGING_DIR:-/var/lib/picho-full-backup}"
RESTIC_TAG="picho-full-platform"
RESTORE_ROOT=""

if [[ "$STAGING_DIR" != /* || "$STAGING_DIR" == "/" ]]; then
  echo "PICHO_FULL_BACKUP_STAGING_DIR must be an absolute non-root path." >&2
  exit 2
fi

if [[ $# -ne 1 ]]; then
  echo "Usage: PICHO_FULL_RESTORE_CONFIRM=YES $0 latest|SNAPSHOT_ID" >&2
  exit 2
fi
if [[ "${PICHO_FULL_RESTORE_CONFIRM:-}" != "YES" ]]; then
  echo "Full restore is destructive. Set PICHO_FULL_RESTORE_CONFIRM=YES after verifying the host and snapshot." >&2
  exit 2
fi
if [[ -z "${RESTIC_REPOSITORY:-}" || -z "${RESTIC_PASSWORD_FILE:-}" ]]; then
  echo "RESTIC_REPOSITORY and RESTIC_PASSWORD_FILE are required." >&2
  exit 2
fi
if [[ ! -f "$RESTIC_PASSWORD_FILE" || -L "$RESTIC_PASSWORD_FILE" ]]; then
  echo "RESTIC_PASSWORD_FILE must name a regular password file." >&2
  exit 2
fi
if ! command -v restic >/dev/null 2>&1; then
  echo "restic is required on the host." >&2
  exit 2
fi

snapshot="$1"
if [[ "$snapshot" != "latest" && ! "$snapshot" =~ ^[a-f0-9]{8,64}$ ]]; then
  echo "Snapshot must be 'latest' or a Restic snapshot ID." >&2
  exit 2
fi

LOCK_FILE="${PICHO_FULL_BACKUP_LOCK_FILE:-/run/lock/picho-full-platform.lock}"
mkdir -p "$(dirname "$LOCK_FILE")"
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  echo "Another Picho full backup or restore operation is already running." >&2
  exit 1
fi

RESTORE_TMPDIR="${PICHO_FULL_RESTORE_TMPDIR:-/var/tmp}"
mkdir -p "$RESTORE_TMPDIR"
restore_root="$(mktemp -d "$RESTORE_TMPDIR/picho-restore.XXXXXX")"
chmod 700 "$restore_root"
trap 'rm -rf -- "$restore_root"' EXIT

restic restore "$snapshot" --tag "$RESTIC_TAG" --target "$restore_root"
restored_staging_root="$restore_root$STAGING_DIR"
mapfile -t stage_metadata < <(find "$restored_staging_root" -mindepth 2 -maxdepth 2 -type f -name backup-metadata.txt -print)
if [[ "${#stage_metadata[@]}" -ne 1 ]]; then
  echo "Selected snapshot must contain exactly one Picho full-platform backup set." >&2
  exit 1
fi
restored_stage="$(dirname "${stage_metadata[0]}")"
if [[ ! -d "$restored_stage/volumes" || ! -s "$restored_stage/database.dump" || ! -s "$restored_stage/volume-map.tsv" ]]; then
  echo "Selected snapshot does not contain a complete Picho full-platform backup." >&2
  exit 1
fi

echo "Stopping all Picho application services and PostgreSQL."
"${COMPOSE[@]}" stop api artifact-worker static-publisher caddy db

while IFS=$'\t' read -r label volume archive_name; do
  [[ -n "$label" && -n "$volume" && -n "$archive_name" ]] || {
    echo "Invalid volume map entry." >&2
    exit 1
  }
  if [[ ! "$volume" =~ ^[a-zA-Z0-9_.-]+$ || "$archive_name" != "$(basename "$archive_name")" ]]; then
    echo "Unsafe volume map entry rejected." >&2
    exit 1
  fi
  archive="$restored_stage/volumes/$archive_name"
  if [[ ! -s "$archive" || -L "$archive" ]]; then
    echo "Missing or invalid volume archive: $archive_name" >&2
    exit 1
  fi
  docker volume inspect "$volume" >/dev/null 2>&1 || docker volume create "$volume" >/dev/null
  mountpoint="$(docker volume inspect --format '{{.Mountpoint}}' "$volume")"
  if [[ -z "$mountpoint" || ! -d "$mountpoint" || "$mountpoint" != /var/lib/docker/volumes/*/_data ]]; then
    echo "Unexpected Docker volume mountpoint for $volume: $mountpoint" >&2
    exit 1
  fi
  if tar -tzf "$archive" | grep -Eq '(^/|(^|/)\.\.(/|$))'; then
    echo "Unsafe path detected in volume archive: $archive_name" >&2
    exit 1
  fi
  echo "Restoring Docker volume: $label ($volume)"
  find "$mountpoint" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +
  tar --numeric-owner --same-owner --same-permissions --xattrs --acls -xzf "$archive" -C "$mountpoint"
done < "$restored_stage/volume-map.tsv"

echo "Starting PostgreSQL and applying database snapshot."
"${COMPOSE[@]}" up -d db
"${COMPOSE[@]}" exec -T db sh -c 'until pg_isready -U picho -d picho; do sleep 1; done'
"${COMPOSE[@]}" exec -T db pg_restore --clean --if-exists --no-owner --no-acl --single-transaction --exit-on-error -U picho -d picho < "$restored_stage/database.dump"

echo "Starting all Picho services."
"${COMPOSE[@]}" up -d
"${COMPOSE[@]}" ps
echo "Full-platform restore completed. Perform application and domain smoke tests before reopening traffic."
