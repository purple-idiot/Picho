#!/usr/bin/env bash
set -Eeuo pipefail

if [[ $# -ne 1 ]]; then
  echo "Usage: $0 /path/to/picho-db-YYYYMMDDTHHMMSSZ.dump" >&2
  exit 2
fi

backup="$(realpath -e -- "$1")"
if [[ -L "$1" || ! -f "$backup" || ! -s "$backup" ]]; then
  echo "Backup must be a non-empty regular file, not a symlink" >&2
  exit 1
fi
checksum="$backup.sha256"
if [[ ! -f "$checksum" || -L "$checksum" ]]; then
  echo "Backup checksum file is missing or invalid: $checksum" >&2
  exit 1
fi

(
  cd "$(dirname "$backup")"
  sha256sum --check --status "$(basename "$checksum")"
) || {
  echo "Backup checksum verification failed" >&2
  exit 1
}

DEPLOY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
docker compose --project-directory "$DEPLOY_DIR" -f "$DEPLOY_DIR/compose.yaml" \
  exec -T db pg_restore --list < "$backup" > /dev/null

echo "Backup checksum and PostgreSQL archive structure are valid: $backup"
