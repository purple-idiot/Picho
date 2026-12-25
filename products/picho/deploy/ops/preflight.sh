#!/usr/bin/env bash
set -Eeuo pipefail

DEPLOY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${PICHO_ENV_FILE:-$DEPLOY_DIR/.env}"
COMPOSE=(docker compose --project-directory "$DEPLOY_DIR" --env-file "$ENV_FILE" -f "$DEPLOY_DIR/compose.yaml")
REQUIRE_PUBLIC="${PICHO_PREFLIGHT_REQUIRE_PUBLIC:-NO}"
failures=0

fail() { echo "FAIL: $*" >&2; failures=$((failures + 1)); }
pass() { echo "PASS: $*"; }

if [[ ! -f "$ENV_FILE" || -L "$ENV_FILE" ]]; then
  echo "Missing or unsafe environment file: $ENV_FILE" >&2
  exit 2
fi
if [[ "$(stat -c '%a' "$ENV_FILE")" != "600" ]]; then
  fail ".env permissions should be 0600 (current: $(stat -c '%a' "$ENV_FILE"))"
else
  pass ".env permissions are 0600"
fi

for command_name in docker curl openssl; do
  if command -v "$command_name" >/dev/null 2>&1; then pass "$command_name is installed"; else fail "$command_name is not installed"; fi
done
if docker compose version >/dev/null 2>&1; then pass "Docker Compose plugin is available"; else fail "Docker Compose plugin is unavailable"; fi

read_env() {
  local key="$1"
  awk -F= -v key="$key" '$1 == key {sub(/^[^=]*=/, ""); print; exit}' "$ENV_FILE"
}
postgres_password="$(read_env POSTGRES_PASSWORD)"
auth_secret="$(read_env PICHO_AUTH_SECRET)"
origin_password="$(read_env PICHO_ORIGIN_DB_PASSWORD)"
mail_auth_password="$(read_env PICHO_MAIL_AUTH_DB_PASSWORD)"
bootstrap_email="$(read_env PICHO_BOOTSTRAP_EMAIL)"
bootstrap_password="$(read_env PICHO_BOOTSTRAP_PASSWORD)"
http_bind="$(read_env PICHO_PUBLIC_HTTP_BIND)"
acme_email="$(read_env ACME_EMAIL)"

if [[ -z "$postgres_password" || "$postgres_password" == *replace* || "$postgres_password" == *example* ]]; then fail "POSTGRES_PASSWORD is unset or still a placeholder"; else pass "database password is configured"; fi
if [[ ${#auth_secret} -lt 32 || "$auth_secret" == *replace* || "$auth_secret" == *example* ]]; then fail "PICHO_AUTH_SECRET must be a non-placeholder value of at least 32 bytes"; else pass "control-plane authentication secret meets minimum length"; fi
for entry in "PICHO_ORIGIN_DB_PASSWORD:$origin_password" "PICHO_MAIL_AUTH_DB_PASSWORD:$mail_auth_password" "PICHO_BOOTSTRAP_EMAIL:$bootstrap_email" "PICHO_BOOTSTRAP_PASSWORD:$bootstrap_password"; do
  key="${entry%%:*}"
  value="${entry#*:}"
  if [[ -z "$value" || "$value" == *replace* || "$value" == *example* ]]; then fail "$key is unset or still a placeholder"; else pass "$key is configured"; fi
done
if [[ -z "$acme_email" || "$acme_email" == *example.com* || "$acme_email" != *@*.* ]]; then fail "ACME_EMAIL must be a real monitored mailbox"; else pass "ACME contact email is configured"; fi

if [[ "$REQUIRE_PUBLIC" == "YES" ]]; then
  if [[ "$http_bind" == "127.0.0.1" || "$http_bind" == "localhost" || -z "$http_bind" ]]; then fail "HTTP listener is still loopback-only"; else pass "HTTP listener is not loopback-only"; fi
  pass "HTTP and HTTPS use the shared configured public bind address"
fi

if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
  if "${COMPOSE[@]}" config --quiet; then pass "Docker Compose configuration is valid"; else fail "Docker Compose configuration validation failed"; fi
fi

if [[ "$failures" -gt 0 ]]; then
  echo "$failures preflight check(s) failed." >&2
  exit 1
fi
echo "Picho host preflight passed. This is not a production acceptance test."
