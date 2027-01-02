#!/usr/bin/env bash
set -Eeuo pipefail

deploy_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$deploy_dir"
[[ -f .env && ! -L .env ]] || { echo "FAIL: protected deploy/.env is required" >&2; exit 1; }
command -v docker >/dev/null
command -v openssl >/dev/null
cert_root="${PICHO_MAIL_CERTS_DIR:-./mail-certs}"
case "$cert_root" in *..*) echo "FAIL: unsafe certificate path" >&2; exit 1;; esac
mkdir -p "$cert_root"
[[ ! -L "$cert_root" ]] || { echo "FAIL: certificate root must not be a symlink" >&2; exit 1; }
cert_root="$(cd "$cert_root" && pwd -P)"
compose=(docker compose --project-directory "$deploy_dir" --env-file "$deploy_dir/.env" -f "$deploy_dir/compose.yaml")

valid_domain() {
  [[ "$1" =~ ^([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$ ]]
}

export_one() {
  local domain="$1" hostname owned storage cert_path key_path ready stage final backup cert_hash key_hash
  valid_domain "$domain" || { echo "FAIL: invalid customer domain: $domain" >&2; return 2; }
  domain="$(printf '%s' "$domain" | tr '[:upper:]' '[:lower:]')"
  hostname="mail.$domain"

  # The DB inventory is the authority for which customer mail hostname may
  # receive a certificate. Caddy independently enforces the same check at
  # issuance time through /internal/tls/authorize.
  owned="$("${compose[@]}" exec -T db psql -U picho -d picho -v domain="$domain" -Atqc \
    "SELECT EXISTS (SELECT 1 FROM picho_mail_domains WHERE lower(domain_name)=lower(:'domain') AND status IN ('verified','active'))")"
  [[ "$owned" == "t" ]] || { echo "FAIL: $domain is not a verified/active Picho mail domain" >&2; return 1; }

  storage="/data/caddy/certificates/acme-v02.api.letsencrypt.org-directory/$hostname"
  cert_path="$storage/$hostname.crt"
  key_path="$storage/$hostname.key"

  # A TLS handshake with the requested SNI causes Caddy on-demand TLS to obtain
  # the certificate. Let's Encrypt must be able to reach this VM on TCP/443.
  echo "Requesting/checking Caddy certificate for $hostname (no DNS records are changed)."
  timeout 20 openssl s_client -connect 127.0.0.1:443 -servername "$hostname" </dev/null >/dev/null 2>&1 || true

  ready=false
  for _ in $(seq 1 90); do
    if "${compose[@]}" exec -T caddy sh -c 'test -s "$1" && test -s "$2"' sh "$cert_path" "$key_path" >/dev/null 2>&1; then
      ready=true
      break
    fi
    sleep 2
  done
  [[ "$ready" == true ]] || {
    echo "FAIL: Caddy has no Let's Encrypt certificate for $hostname; check public DNS, TCP/443 reachability and Caddy authorization logs." >&2
    return 1
  }

  stage="$(mktemp -d "$cert_root/.$hostname.stage.XXXXXX")"
  backup=""
  cleanup() { [[ -n "${stage:-}" && -d "$stage" ]] && rm -rf -- "$stage"; }
  trap cleanup RETURN
  "${compose[@]}" cp "caddy:$cert_path" "$stage/fullchain.pem" >/dev/null
  "${compose[@]}" cp "caddy:$key_path" "$stage/privkey.pem" >/dev/null
  [[ -s "$stage/fullchain.pem" && -s "$stage/privkey.pem" ]] || {
    echo "FAIL: Caddy certificate export is incomplete for $hostname" >&2; return 1;
  }
  openssl x509 -in "$stage/fullchain.pem" -noout -checkhost "$hostname" >/dev/null
  openssl x509 -in "$stage/fullchain.pem" -noout -checkend 2592000 >/dev/null
  cert_hash="$(openssl x509 -in "$stage/fullchain.pem" -pubkey -noout | openssl pkey -pubin -outform DER 2>/dev/null | sha256sum | awk '{print $1}')"
  key_hash="$(openssl pkey -in "$stage/privkey.pem" -pubout -outform DER 2>/dev/null | sha256sum | awk '{print $1}')"
  [[ -n "$cert_hash" && "$cert_hash" == "$key_hash" ]] || {
    echo "FAIL: certificate/private-key mismatch for $hostname" >&2; return 1;
  }
  chmod 0700 "$stage"
  chmod 0600 "$stage/privkey.pem"
  chmod 0644 "$stage/fullchain.pem"

  final="$cert_root/$hostname"
  if [[ -e "$final" ]]; then
    backup="$cert_root/.$hostname.previous.$(date -u +%Y%m%dT%H%M%SZ)"
    mv -- "$final" "$backup"
  fi
  if ! mv -- "$stage" "$final"; then
    [[ -n "$backup" && -d "$backup" && ! -e "$final" ]] && mv -- "$backup" "$final"
    echo "FAIL: could not publish certificate for $hostname" >&2
    return 1
  fi
  stage=""
  trap - RETURN
  echo "PASS: installed Caddy/Let's Encrypt certificate for $hostname"
}

mode="${1:-}"
case "$mode" in
  --domain)
    domain="${2:-}"
    [[ -n "$domain" ]] || { echo "FAIL: --domain requires a customer domain" >&2; exit 2; }
    export_one "$domain"
    ;;
  --renew-all)
    mapfile -t domains < <("${compose[@]}" exec -T db psql -U picho -d picho -Atqc \
      "SELECT lower(domain_name) FROM picho_mail_domains WHERE status IN ('verified','active') ORDER BY lower(domain_name)")
    for domain in "${domains[@]}"; do
      [[ -n "$domain" ]] || continue
      export_one "$domain"
    done
    ;;
  *)
    echo "Usage: $0 --domain CUSTOMER_DOMAIN | --renew-all" >&2
    exit 2
    ;;
esac

# SNI maps are generated at daemon startup. Restart only the mail daemons
# that are already running; no queues, mailbox volumes or DB rows are touched.
postfix="$("${compose[@]}" --profile mail ps --status running -q postfix 2>/dev/null || true)"
dovecot="$("${compose[@]}" --profile mail ps --status running -q dovecot 2>/dev/null || true)"
[[ -z "$postfix" ]] || "${compose[@]}" --profile mail restart postfix
[[ -z "$dovecot" ]] || "${compose[@]}" --profile mail restart dovecot
