#!/usr/bin/env bash
set -Eeuo pipefail

# PH-MAIL-08 host preflight. Read-only: validates local secrets, TLS material,
# Compose rendering and canonical mail-host DNS. It does not start services,
# change firewall rules, publish DNS, or enable customer mail.
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$script_dir"

fail() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
need() { command -v "$1" >/dev/null 2>&1 || fail "required command not found: $1"; }
required() {
  local name="$1" value="${!1:-}"
  [[ -n "$value" ]] || fail "$name is not set"
  [[ "$value" != *replace-* ]] || fail "$name still contains a placeholder"
}
check_keypair() {
  local cert="$1" key="$2" hostname="$3" label="$4"
  [[ -s "$cert" ]] || fail "$label certificate missing: $cert"
  [[ -s "$key" ]] || fail "$label private key missing: $key"
  local mode
  mode="$(stat -c '%a' "$key")"
  [[ "$mode" == 400 || "$mode" == 600 ]] || fail "$label private key mode must be 0400 or 0600 (got $mode)"
  openssl x509 -in "$cert" -noout -checkhost "$hostname" >/dev/null 2>&1 || fail "$label certificate does not cover $hostname"
  openssl x509 -in "$cert" -noout -checkend 2592000 >/dev/null 2>&1 || fail "$label certificate expires within 30 days or is invalid"
  local cert_hash key_hash
  cert_hash="$(openssl x509 -in "$cert" -pubkey -noout | openssl pkey -pubin -outform DER 2>/dev/null | sha256sum | awk '{print $1}')"
  key_hash="$(openssl pkey -in "$key" -pubout -outform DER 2>/dev/null | sha256sum | awk '{print $1}')"
  [[ -n "$cert_hash" && "$cert_hash" == "$key_hash" ]] || fail "$label certificate and private key do not match"
}

need docker
need openssl
need dig
need sha256sum
need stat
need python3

[[ -f .env ]] || fail "deploy/.env is missing; copy .env.example and configure secrets"
set -a
# shellcheck disable=SC1091
source .env
set +a

required PICHO_MAIL_PLATFORM_HOSTNAME
required PICHO_MAIL_PROVISIONER_TOKEN
required PICHO_MAIL_INGRESS_SECRET
required PICHO_POSTFIX_RELAY_HOST
required PICHO_POSTFIX_RELAY_PORT
required PICHO_POSTFIX_RELAY_MODE
required PICHO_POSTFIX_RELAY_USERNAME
required PICHO_POSTFIX_RELAY_PASSWORD
required PICHO_MAIL_DKIM_ENCRYPTION_KEY
required PICHO_ROUNDCUBE_DES_KEY
required PICHO_WEBMAIL_HOSTNAME
required PICHO_WEBMAIL_URL

[[ "${PICHO_MAIL_SERVICE_ENABLED:-false}" == "false" ]] || fail "keep PICHO_MAIL_SERVICE_ENABLED=false during preflight"
[[ "$PICHO_WEBMAIL_URL" == "https://$PICHO_WEBMAIL_HOSTNAME" ]] || fail "PICHO_WEBMAIL_URL must exactly match the HTTPS webmail hostname"
[[ "$PICHO_ROUNDCUBE_DES_KEY" =~ ^[A-Za-z0-9+/]{24}$ ]] || fail "PICHO_ROUNDCUBE_DES_KEY must be exactly 24 alphanumeric/base64 characters"
(( ${#PICHO_MAIL_PROVISIONER_TOKEN} >= 32 )) || fail "PICHO_MAIL_PROVISIONER_TOKEN must contain at least 32 characters"
(( ${#PICHO_MAIL_INGRESS_SECRET} >= 32 )) || fail "PICHO_MAIL_INGRESS_SECRET must contain at least 32 characters"

# Support authenticated SMTP relays using either STARTTLS/587 or implicit TLS/465.
[[ "$PICHO_POSTFIX_RELAY_HOST" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]] || fail "PICHO_POSTFIX_RELAY_HOST must be a valid DNS hostname"
case "$PICHO_POSTFIX_RELAY_MODE:$PICHO_POSTFIX_RELAY_PORT" in
  starttls:587|tls:465) ;;
  *) fail "Postfix relay must use STARTTLS on port 587 or implicit TLS on port 465" ;;
esac
case "$PICHO_POSTFIX_RELAY_USERNAME$PICHO_POSTFIX_RELAY_PASSWORD" in
  *$'\n'*) fail "Postfix relay credentials must not contain newline characters" ;;
esac

python3 - "$PICHO_MAIL_DKIM_ENCRYPTION_KEY" <<'PY'
import base64, sys
value = sys.argv[1]
try:
    raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
except Exception:
    raise SystemExit("FAIL: PICHO_MAIL_DKIM_ENCRYPTION_KEY is not valid URL-safe Base64")
if len(raw) != 32:
    raise SystemExit("FAIL: PICHO_MAIL_DKIM_ENCRYPTION_KEY must decode to exactly 32 bytes")
PY

# Customer-facing mail hostnames are derived per tenant and served by SNI.
cert_root="${PICHO_MAIL_CERTS_DIR:-./mail-certs}"
cert_count=0
for cert_dir in "$cert_root"/*; do
  [[ -d "$cert_dir" ]] || continue
  hostname="${cert_dir##*/}"
  [[ "$hostname" == mail.* ]] || fail "invalid customer mail certificate directory: $hostname"
  check_keypair "$cert_dir/fullchain.pem" "$cert_dir/privkey.pem" "$hostname" "customer mail"
  cert_count=$((cert_count+1))
done

# Only the shared platform identity owns the server reverse-DNS/PTR identity.
mapfile -t addresses < <(dig +short A "$PICHO_MAIL_PLATFORM_HOSTNAME" | awk '/^[0-9]+\\.[0-9]+\\.[0-9]+\\.[0-9]+$/')
(( "${#addresses[@]}" > 0 )) || fail "no public A record found for $PICHO_MAIL_PLATFORM_HOSTNAME"
for address in "${addresses[@]}"; do
  ptr="$(dig +short -x "$address" | sed 's/\\.$//' | tr '[:upper:]' '[:lower:]')"
  [[ "$ptr" == "${PICHO_MAIL_PLATFORM_HOSTNAME,,}" ]] || fail "PTR for $address does not match platform identity $PICHO_MAIL_PLATFORM_HOSTNAME"
done

docker compose config --quiet || fail "base Compose configuration failed"
docker compose --profile mail config --quiet || fail "mail-profile Compose configuration failed"

printf 'PASS: secrets are present and structurally valid (values not displayed)\n'
printf 'PASS: mail and adapter TLS certificates cover configured hostnames, match keys and have >30 days validity\n'
printf 'PASS: %s A record(s) have matching PTR records\n' "${#addresses[@]}"
printf 'PASS: base and mail-profile Compose configurations render\n'
printf 'SAFE: no services started; mail remains disabled; no firewall or DNS changes made\n'
