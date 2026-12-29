#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

TARGET_COMMIT="${1:-}"
if [[ ! "$TARGET_COMMIT" =~ ^[0-9a-f]{40}$ ]]; then
  echo "Usage: $0 <40-character-commit-sha>" >&2
  exit 2
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/../../../.." && pwd)"
DEPLOY_DIR="$REPO_DIR/products/picho/deploy"
ENV_FILE="${PICHO_ENV_FILE:-$DEPLOY_DIR/.env}"
BACKUP_DIR="${PICHO_BACKUP_DIR:-${HOME}/.local/share/picho/backups}"
BRANCH="feature/picho-hosting"
COMPOSE=(docker compose --project-directory "$DEPLOY_DIR" --env-file "$ENV_FILE" -f "$DEPLOY_DIR/compose.yaml")
MAIL_COMPOSE=(docker compose --profile mail --project-directory "$DEPLOY_DIR" --env-file "$ENV_FILE" -f "$DEPLOY_DIR/compose.yaml")

if [[ ! -f "$ENV_FILE" || -L "$ENV_FILE" ]]; then
  echo "Missing or unsafe deployment environment file: $ENV_FILE" >&2
  exit 1
fi
if [[ "$(stat -c '%a' "$ENV_FILE")" != "600" ]]; then
  echo "Deployment .env must have permissions 0600." >&2
  exit 1
fi
if [[ "$(git -C "$REPO_DIR" branch --show-current)" != "$BRANCH" ]]; then
  echo "Refusing deployment: repository is not on $BRANCH." >&2
  exit 1
fi
# Preserve VM-local secrets, dated environment backups and TLS material.
# Only these known untracked paths are exempt; all tracked modifications still block.
unexpected_changes="$(
  git -C "$REPO_DIR" status --porcelain --untracked-files=all |
  while IFS= read -r entry; do
    status="${entry:0:2}"
    path="${entry:3}"
    if [[ "$status" == "??" ]]; then
      case "$path" in
        products/picho/deploy/.env|products/picho/deploy/.env.backup-*|products/picho/deploy/.env.pre-mail-hostname.*|products/picho/deploy/.env.pre-mail-certificates.*|products/picho/deploy/Caddyfile.domain-tls-backup|products/picho/deploy/mail-adapter-tls/*|products/picho/deploy/mail-tls/*) continue ;;
      esac
    fi
    printf '%s\\n' "$entry"
  done
)"
if [[ -n "$unexpected_changes" ]]; then
  echo "Refusing deployment: repository working tree has unexpected changes." >&2
  printf '%s\\n' "$unexpected_changes" >&2
  exit 1
fi

echo "Fetching the approved Picho branch."
git -C "$REPO_DIR" fetch --no-tags origin "$BRANCH"
REMOTE_COMMIT="$(git -C "$REPO_DIR" rev-parse FETCH_HEAD)"
if ! git -C "$REPO_DIR" merge-base --is-ancestor "$TARGET_COMMIT" "$REMOTE_COMMIT"; then
  echo "Refusing deployment: requested commit is not an ancestor of the approved remote branch head." >&2
  echo "Requested: $TARGET_COMMIT" >&2
  echo "Remote:    $REMOTE_COMMIT" >&2
  exit 1
fi
CHANGED_PATHS="$(git -C "$REPO_DIR" diff --name-only "$TARGET_COMMIT" "$REMOTE_COMMIT")"
if [[ "$CHANGED_PATHS" != "products/picho/deploy/DEPLOY-REQUEST" ]]; then
  echo "Refusing deployment: remote changes after the tested release include files other than DEPLOY-REQUEST." >&2
  printf 'Changed paths:\n%s\n' "$CHANGED_PATHS" >&2
  exit 1
fi
if [[ "$(git -C "$REPO_DIR" rev-parse HEAD)" != "$TARGET_COMMIT" ]]; then
  echo "Refusing deployment: VM checkout is not exactly the tested release commit." >&2
  echo "Expected: $TARGET_COMMIT" >&2
  echo "Actual:   $(git -C "$REPO_DIR" rev-parse HEAD)" >&2
  exit 1
fi

export PICHO_IMAGE_TAG="$TARGET_COMMIT"
# Mail services are part of this approved deployment. Validate the complete mail
# profile before changing any running services; do not expose public listeners here.
export PICHO_MAIL_SERVICE_ENABLED=true
"${COMPOSE[@]}" config --quiet
"${MAIL_COMPOSE[@]}" config --quiet

echo "Pulling commit-pinned Picho core and mail service images."
"${MAIL_COMPOSE[@]}" pull api publisher notification-worker sla-worker origin postfix dovecot rspamd mail-adapter mail-provisioner-worker mail-operations-worker roundcube

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP="$BACKUP_DIR/picho-predeploy-$STAMP-$TARGET_COMMIT.dump"
TEMP="$BACKUP.tmp.$$"
trap 'rm -f "$TEMP"' EXIT

echo "Creating a pre-deployment PostgreSQL backup."
"${COMPOSE[@]}" exec -T db pg_dump -U picho -d picho --format=custom --no-owner --no-acl > "$TEMP"
if [[ ! -s "$TEMP" ]]; then
  echo "Database backup is empty; aborting deployment." >&2
  exit 1
fi
mv "$TEMP" "$BACKUP"
chmod 600 "$BACKUP"
(
  cd "$BACKUP_DIR"
  sha256sum "$(basename "$BACKUP")" > "$BACKUP.sha256"
)
chmod 600 "$BACKUP.sha256"
"${COMPOSE[@]}" exec -T db pg_restore --list < "$BACKUP" >/dev/null
(
  cd "$BACKUP_DIR"
  sha256sum --check "$(basename "$BACKUP").sha256"
)
echo "Verified pre-deployment backup: $BACKUP"

echo "Applying checksum-verified database migrations."
"${COMPOSE[@]}" exec -T db sh /usr/local/bin/picho-migrate

echo "Starting core and mail services with the exact published image tag."
if ! "${MAIL_COMPOSE[@]}" up -d --no-build; then
  echo "Compose startup failed; collecting redacted mail-service diagnostics." >&2
  "${MAIL_COMPOSE[@]}" ps -a >&2 || true
  for service in nginx postfix dovecot mail-adapter; do
    echo "--- ${service} container state ---" >&2
    id="$("${MAIL_COMPOSE[@]}" ps -a -q "$service" | head -n 1)"
    if [[ -n "$id" ]]; then
      docker inspect --format 'state={{.State.Status}} exit={{.State.ExitCode}} error={{.State.Error}} health={{if .State.Health}}{{.State.Health.Status}}{{else}}n/a{{end}}' "$id" >&2 || true
      docker inspect --format '{{if .State.Health}}{{range .State.Health.Log}}{{printf "health: %s\\n" .Output}}{{end}}{{end}}' "$id" 2>/dev/null |
        sed -E 's/[[:alnum:]._%+-]+@[[:alnum:].-]+\\.[A-Za-z]{2,}/[redacted-email]/g; s/([0-9]{1,3}\\.){3}[0-9]{1,3}/[redacted-ip]/g' >&2 || true
    fi
    "${MAIL_COMPOSE[@]}" logs --no-color --tail=80 "$service" 2>/dev/null |
      sed -E 's/[[:alnum:]._%+-]+@[[:alnum:].-]+\\.[A-Za-z]{2,}/[redacted-email]/g; s/([0-9]{1,3}\\.){3}[0-9]{1,3}/[redacted-ip]/g' >&2 || true
  done
  exit 1
fi

# Nginx resolves the API and origin service names when its worker starts.
# Compose may keep nginx running while recreating an upstream container, leaving
# nginx with the old container IP and causing 502 responses. Recreate nginx
# after all upstream services have been started to refresh Docker DNS resolution.
"${MAIL_COMPOSE[@]}" up -d --no-build --no-deps --force-recreate nginx

wait_for_health() {
  local service="$1" id status attempt
  id="$("${MAIL_COMPOSE[@]}" ps -q "$service")"
  if [[ -z "$id" ]]; then
    echo "Service container not found: $service" >&2
    return 1
  fi
  for attempt in $(seq 1 30); do
    status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$id")"
    if [[ "$status" == "healthy" || "$status" == "running" ]]; then
      echo "PASS: $service is $status"
      return 0
    fi
    if [[ "$status" == "unhealthy" || "$status" == "exited" || "$status" == "dead" ]]; then
      echo "FAIL: $service is $status" >&2
      "${MAIL_COMPOSE[@]}" logs --tail=80 "$service" >&2 || true
      return 1
    fi
    sleep 5
    id="$("${MAIL_COMPOSE[@]}" ps -q "$service")"
  done
  echo "Timed out waiting for $service health." >&2
  "${MAIL_COMPOSE[@]}" logs --tail=80 "$service" >&2 || true
  return 1
}

wait_for_health db
wait_for_health api
wait_for_health origin
wait_for_health nginx
wait_for_health postfix
wait_for_health dovecot
wait_for_health rspamd
wait_for_health mail-adapter
wait_for_health roundcube
curl --fail --silent --show-error --max-time 10 http://127.0.0.1:8080/health/live >/dev/null

echo "Deployment succeeded."
echo "Commit: $TARGET_COMMIT"
echo "Backup: $BACKUP"
"${MAIL_COMPOSE[@]}" ps
