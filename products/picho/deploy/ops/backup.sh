#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

DEPLOY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKUP_DIR="${PICHO_BACKUP_DIR:-/var/backups/picho}"
RETENTION_DAYS="${PICHO_BACKUP_RETENTION_DAYS:-14}"
COMPOSE=(docker compose --project-directory "$DEPLOY_DIR" -f "$DEPLOY_DIR/compose.yaml")

if ! [[ "$RETENTION_DAYS" =~ ^[1-9][0-9]*$ ]]; then
  echo "PICHO_BACKUP_RETENTION_DAYS must be a positive integer" >&2
  exit 2
fi

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
stamp="$(date -u +%Y%m%dT%H%M%SZ)-$"
backup="$BACKUP_DIR/picho-db-$stamp.dump"
temporary="$backup.tmp.$$"
checksum_tmp="$backup.sha256.tmp.$$"
trap 'rm -f "$temporary" "$checksum_tmp"' EXIT

"${COMPOSE[@]}" exec -T db pg_dump -U picho -d picho --format=custom --no-owner --no-acl > "$temporary"
if [[ ! -s "$temporary" ]]; then
  echo "Database dump is empty; refusing to publish backup" >&2
  exit 1
fi
chmod 600 "$temporary"
mv "$temporary" "$backup"
(
  cd "$BACKUP_DIR"
  sha256sum "$(basename "$backup")" > "$checksum_tmp"
)
chmod 600 "$checksum_tmp"
mv "$checksum_tmp" "$backup.sha256"
trap - EXIT

find "$BACKUP_DIR" -maxdepth 1 -type f -name 'picho-db-*.dump' -mtime "+$RETENTION_DAYS" -print0 |
while IFS= read -r -d '' old_backup; do
  rm -f -- "$old_backup" "$old_backup.sha256"
done

echo "Backup created: $backup"
echo "SHA-256: $(awk '{print $1}' "$backup.sha256")"
