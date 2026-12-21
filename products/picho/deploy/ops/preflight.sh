#!/usr/bin/env bash
set -Eeuo pipefail

DEPLOY_DIR="$(cd "$(dirname "\${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="\${PICHO_ENV_FILE:-$DEPLOY_DIR/.env}"
COMPOSE=(docker compose --project-directory "$DEPLOY_DIR" --env-file "$ENV_FILE" -f "$DEPLOY_DIR/compose.yaml")
REQUIRE_PUBLIC="\${PICHO_PREFLIGHT_REQUIRE_PUBLIC:-NO}"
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
  awk -F= -v key="$key" '$1 == key {sub(/^[^=]*=/, ""); print; exit}' "$ENV_FILE" | sed 's/^["'\'']//; s/["'\'']$//'
}
postgres_password="$(read_env POSTGRES_PASSWORD)"
jwt_secret="$(read_env PICHO_JWT_SECRET)"
http_bind="$(read_env PICHO_HTTP_BIND)"
http_port="$(read_env PICHO_HTTP_PORT)"
https_bind="$(read_env PICHO_HTTPS_BIND)"
https_port="$(read_env PICHO_HTTPS_PORT)"
acme_email="$(read_env ACME_EMAIL)"

if [[ -z "$postgres_password" || "$postgres_password" == *replace* || "$postgres_password" == *example* ]]; then fail "POSTGRES_PASSWORD is unset or still a placeholder"; else pass "database password is configured"; fi
if [[ \${#jwt_secret} -lt 32 || "$jwt_secret" == *replace* || "$jwt_secret" == *example* ]]; then fail "PICHO_JWT_SECRET must be a non-placeholder value of at least 32 bytes"; else pass "JWT signing secret meets minimum length"; fi
if [[ -z "$acme_email" || "$acme_email" == *example.com* || "$acme_email" != *@*.* ]]; then fail "ACME_EMAIL must be a real monitored mailbox"; else pass "ACME contact email is configured"; fi

if [[ "$REQUIRE_PUBLIC" == "YES" ]]; then
  if [[ "$http_bind" == "127.0.0.1" || "$http_bind" == "localhost" || -z "$http_bind" ]]; then fail "HTTP listener is still loopback-only"; else pass "HTTP listener is not loopback-only"; fi
  if [[ "$https_bind" == "127.0.0.1" || "$https_bind" == "localhost" || -z "$https_bind" ]]; then fail "HTTPS listener is still loopback-only"; else pass "HTTPS listener is not loopback-only"; fi
  [[ "$http_port" == "80" ]] && pass "HTTP is mapped to port 80" || fail "public HTTP port must be 80"
  [[ "$https_port" == "443" ]] && pass "HTTPS is mapped to port 443" || fail "public HTTPS port must be 443"
fi

if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
  if "\${COMPOSE[@]}" config --quiet; then pass "Docker Compose configuration is valid"; else fail "Docker Compose configuration validation failed"; fi
fi

if [[ "$failures" -gt 0 ]]; then
  echo "$failures preflight check(s) failed." >&2
  exit 1
fi
echo "Picho host preflight passed. This is not a production acceptance test."
