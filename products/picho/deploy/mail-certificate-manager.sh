#!/usr/bin/env bash
set -Eeuo pipefail
deploy_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$deploy_dir"
[[ -f .env && ! -L .env ]] || { echo "FAIL: protected deploy/.env is required" >&2; exit 1; }
set -a
# shellcheck disable=SC1091
source .env
set +a
: "${PICHO_CLOUDFLARE_API_TOKEN:?PICHO_CLOUDFLARE_API_TOKEN is required}"
cert_root="${PICHO_MAIL_CERTS_DIR:-./mail-certs}"
case "$cert_root" in *..*) echo "FAIL: unsafe certificate path" >&2; exit 1;; esac
mkdir -p "$cert_root" "$HOME/.acme.sh"
[[ ! -L "$cert_root" ]] || { echo "FAIL: certificate root must not be a symlink" >&2; exit 1; }
cert_root="$(cd "$cert_root" && pwd -P)"
acme_home="$HOME/.acme.sh"
compose=(docker compose --project-directory "$deploy_dir" --env-file "$deploy_dir/.env" -f "$deploy_dir/compose.yaml")

valid_domain() {
  [[ "$1" =~ ^([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$ ]]
}
assert_domain_is_owned() {
  local domain="$1" found
  found="$("${compose[@]}" exec -T db psql -U picho -d picho -v domain="$domain" -Atqc \
    "SELECT EXISTS (SELECT 1 FROM picho_mail_domains m JOIN picho_domain_connections d ON d.tenant_id=m.tenant_id AND lower(d.hostname)=lower(m.domain_name) WHERE lower(m.domain_name)=lower(:'domain') AND m.status IN ('verified','active') AND d.connection_type='ns' AND d.status='active' AND d.provider_name='cloudflare' AND d.provider_zone_id IS NOT NULL)")"
  [[ "$found" == "t" ]] || { echo "FAIL: no verified Picho mail-domain record for $domain" >&2; exit 1; }
}
acme() {
  docker run --rm -e CF_Token="$PICHO_CLOUDFLARE_API_TOKEN" \
    -v "$acme_home:/acme.sh" neilpang/acme.sh:latest "$@"
}
install_one() {
  local hostname="$1" final export_dir stage backup cert_hash key_hash
  final="$cert_root/$hostname"
  # Keep ACME's configured install target stable so --cron can renew into it.
  export_dir="$cert_root/.$hostname.acme-export"
  mkdir -p "$export_dir"
  chmod 0700 "$export_dir"
  docker run --rm -v "$acme_home:/acme.sh" -v "$export_dir:/cert-out" \
    neilpang/acme.sh:latest --install-cert -d "$hostname" --ecc \
    --key-file /cert-out/privkey.pem --fullchain-file /cert-out/fullchain.pem
  [[ -s "$export_dir/fullchain.pem" && -s "$export_dir/privkey.pem" ]] || {
    echo "FAIL: incomplete ACME certificate for $hostname" >&2; exit 1;
  }
  stage="$(mktemp -d "$cert_root/.$hostname.stage.XXXXXX")"
  cp -- "$export_dir/fullchain.pem" "$stage/fullchain.pem"
  cp -- "$export_dir/privkey.pem" "$stage/privkey.pem"
  openssl x509 -in "$stage/fullchain.pem" -noout -checkhost "$hostname" >/dev/null
  openssl x509 -in "$stage/fullchain.pem" -noout -checkend 2592000 >/dev/null
  cert_hash="$(openssl x509 -in "$stage/fullchain.pem" -pubkey -noout | openssl pkey -pubin -outform DER 2>/dev/null | sha256sum | awk '{print $1}')"
  key_hash="$(openssl pkey -in "$stage/privkey.pem" -pubout -outform DER 2>/dev/null | sha256sum | awk '{print $1}')"
  [[ -n "$cert_hash" && "$cert_hash" == "$key_hash" ]] || {
    rm -rf -- "$stage"; echo "FAIL: certificate/private-key mismatch for $hostname" >&2; exit 1;
  }
  chmod 0700 "$stage"
  chmod 0600 "$stage/privkey.pem"
  chmod 0644 "$stage/fullchain.pem"
  if [[ -e "$final" ]]; then
    backup="$cert_root/.$hostname.previous.$(date -u +%Y%m%dT%H%M%SZ)"
    mv -- "$final" "$backup"
  fi
  if ! mv -- "$stage" "$final"; then
    [[ -n "${backup:-}" && -d "$backup" && ! -e "$final" ]] && mv -- "$backup" "$final"
    echo "FAIL: could not install certificate for $hostname" >&2; exit 1
  fi
  echo "PASS: installed verified TLS certificate for $hostname"
}
restart_mail_if_running() {
  local postfix dovecot
  postfix="$("${compose[@]}" --profile mail ps --status running -q postfix 2>/dev/null || true)"
  dovecot="$("${compose[@]}" --profile mail ps --status running -q dovecot 2>/dev/null || true)"
  if [[ -n "$postfix" ]]; then "${compose[@]}" --profile mail restart postfix; fi
  if [[ -n "$dovecot" ]]; then "${compose[@]}" --profile mail restart dovecot; fi
}
mode="${1:-}"
case "$mode" in
  --domain)
    domain="${2:-}"
    valid_domain "$domain" || { echo "FAIL: supply a valid customer domain" >&2; exit 2; }
    domain="$(printf '%s' "$domain" | tr '[:upper:]' '[:lower:]')"
    assert_domain_is_owned "$domain"
    hostname="mail.$domain"
    acme --issue --dns dns_cf -d "$hostname" --server letsencrypt --keylength ec-384 --dnssleep 30
    install_one "$hostname"
    restart_mail_if_running
    ;;
  --renew-all)
    acme --cron
    mapfile -t domains < <("${compose[@]}" exec -T db psql -U picho -d picho -Atqc \
      "SELECT lower(domain_name) FROM picho_mail_domains WHERE status IN ('verified','active') ORDER BY lower(domain_name)")
    for domain in "${domains[@]}"; do
      valid_domain "$domain" || { echo "FAIL: invalid domain in Picho inventory" >&2; exit 1; }
      hostname="mail.$domain"
      if [[ ! -s "$acme_home/${hostname}_ecc/fullchain.cer" ]]; then
        acme --issue --dns dns_cf -d "$hostname" --server letsencrypt --keylength ec-384 --dnssleep 30
      fi
      install_one "$hostname"
    done
    restart_mail_if_running
    ;;
  *)
    echo "Usage: $0 --domain CUSTOMER_DOMAIN | --renew-all" >&2
    exit 2
    ;;
esac
