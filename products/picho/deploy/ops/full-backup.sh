#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEPLOY_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
COMPOSE=(docker compose --project-name "${PICHO_FULL_BACKUP_PROJECT_NAME:-picho}" --project-directory "${PICHO_FULL_BACKUP_PROJECT_DIR:-$DEPLOY_DIR}" -f "${PICHO_FULL_BACKUP_COMPOSE_FILE:-$DEPLOY_DIR/compose.yaml}")
STAGING_DIR="${PICHO_FULL_BACKUP_STAGING_DIR:-/var/lib/picho-full-backup}"
RESTIC_TAG="picho-full-platform"
STOPPED=0

if [[ "$STAGING_DIR" != /* || "$STAGING_DIR" == "/" ]]; then
  echo "PICHO_FULL_BACKUP_STAGING_DIR must be an absolute non-root path." >&2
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
if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is required on the host." >&2
  exit 2
fi

LOCK_FILE="${PICHO_FULL_BACKUP_LOCK_FILE:-/run/lock/picho-full-platform.lock}"
mkdir -p "$(dirname "$LOCK_FILE")"
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  echo "Another Picho full backup or restore operation is already running." >&2
  exit 1
fi

restart_services() {
  if [[ "$STOPPED" -eq 1 ]]; then
    echo "Restarting Picho services after backup window."
    "${COMPOSE[@]}" up -d || echo "WARNING: Picho services did not restart; inspect Compose status." >&2
  fi
}
trap restart_services EXIT

mkdir -p "$STAGING_DIR"
chmod 700 "$STAGING_DIR"
find "$STAGING_DIR" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +
stamp="$(date -u +%Y%m%dT%H%M%SZ)-$$"
stage="$STAGING_DIR/$stamp"
mkdir -m 700 "$stage"
mkdir -m 700 "$stage/volumes"

echo "Stopping API, workers and Caddy to create a consistent snapshot."
STOPPED=1
"${COMPOSE[@]}" stop api artifact-worker static-publisher caddy

"${COMPOSE[@]}" exec -T db pg_dump -U picho -d picho --format=custom --no-owner --no-acl > "$stage/database.dump"
test -s "$stage/database.dump"
chmod 600 "$stage/database.dump"

"${COMPOSE[@]}" stop db

container_id() {
  local service="$1"
  local id
  id="$("${COMPOSE[@]}" ps -aq "$service" | head -n 1)"
  if [[ -z "$id" ]]; then
    echo "Could not find Compose container for service: $service" >&2
    return 1
  fi
  printf '%s' "$id"
}

volume_for() {
  local service="$1" destination="$2" id volume
  id="$(container_id "$service")"
  volume="$(docker inspect --format "{{range .Mounts}}{{if eq .Destination \"$destination\"}}{{.Name}}{{end}}{{end}}" "$id")"
  if [[ -z "$volume" || ! "$volume" =~ ^[a-zA-Z0-9_.-]+$ ]]; then
    echo "Expected a named Docker volume at $service:$destination" >&2
    return 1
  fi
  printf '%s' "$volume"
}

declare -A seen=()
record_volume() {
  local label="$1" service="$2" destination="$3" volume mountpoint archive
  volume="$(volume_for "$service" "$destination")"
  if [[ -n "${seen[$volume]:-}" ]]; then
    return 0
  fi
  seen[$volume]=1
  mountpoint="$(docker volume inspect --format '{{.Mountpoint}}' "$volume")"
  if [[ -z "$mountpoint" || ! -d "$mountpoint" ]]; then
    echo "Docker volume mountpoint unavailable: $volume" >&2
    return 1
  fi
  archive="$stage/volumes/$label.tar.gz"
  tar --numeric-owner --xattrs --acls -czf "$archive" -C "$mountpoint" .
  chmod 600 "$archive"
  printf '%s\t%s\t%s\n' "$label" "$volume" "$(basename "$archive")" >> "$stage/volume-map.tsv"
}

record_volume postgres db /var/lib/postgresql/data
record_volume artifacts api /var/lib/picho/artifacts
record_volume releases static-publisher /var/lib/picho/releases
record_volume caddy-data caddy /data
record_volume caddy-config caddy /config
chmod 600 "$stage/volume-map.tsv"

cat > "$stage/backup-metadata.txt" <<EOF
created_utc=$stamp
hostname=$(hostname)
compose_project_directory=$DEPLOY_DIR
backup_scope=postgresql,artifacts,releases,caddy-data,caddy-config
restic_tag=$RESTIC_TAG
EOF
chmod 600 "$stage/backup-metadata.txt"

echo "Uploading encrypted full-platform snapshot to configured Restic repository."
restic backup --tag picho --tag "$RESTIC_TAG" --host "$(hostname)" "$stage"
restic check

echo "Applying Restic retention policy."
restic forget --tag "$RESTIC_TAG" --keep-daily 14 --keep-weekly 8 --keep-monthly 12 --prune

echo "Full-platform backup completed and repository check passed."
