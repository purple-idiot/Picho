#!/bin/sh
set -eu

test -s /run/picho-mail/tls/fullchain.pem || {
  echo "picho-dovecot: missing TLS certificate" >&2
  exit 1
}
test -s /run/picho-mail/tls/privkey.pem || {
  echo "picho-dovecot: missing TLS private key" >&2
  exit 1
}
key_mode="$(stat -c "%a" /run/picho-mail/tls/privkey.pem)"
case "$key_mode" in
  400|600) ;;
  *)
    echo "picho-dovecot: TLS private key must have mode 0400 or 0600" >&2
    exit 1
    ;;
esac

# Generate Dovecot local_name blocks from the same per-domain certificate
# inventory used by Postfix. The directory is ephemeral and rebuilt at startup.
install -d -o root -g root -m 0755 /run/dovecot /run/picho-mail/config
sni_config="/run/picho-mail/config/dovecot-sni.conf"
: > "$sni_config"
for cert_dir in /run/picho-mail/certs/*; do
  [ -d "$cert_dir" ] || continue
  hostname="${cert_dir##*/}"
  case "$hostname" in
    ''|*[!A-Za-z0-9.-]*|.*|*.) echo "picho-dovecot: invalid certificate hostname directory" >&2; exit 1 ;;
  esac
  cert="$cert_dir/fullchain.pem"
  key="$cert_dir/privkey.pem"
  test -s "$cert" && test -s "$key" || {
    echo "picho-dovecot: incomplete certificate pair for $hostname" >&2
    exit 1
  }
  openssl x509 -in "$cert" -noout -checkhost "$hostname" >/dev/null 2>&1 || {
    echo "picho-dovecot: certificate does not cover $hostname" >&2
    exit 1
  }
  key_mode="$(stat -c "%a" "$key")"
  case "$key_mode" in 400|600) ;; *) echo "picho-dovecot: invalid private-key mode for $hostname" >&2; exit 1 ;; esac
  cat >> "$sni_config" <<EOF
local_name $hostname {
  ssl_cert = <$cert
  ssl_key = <$key
}
EOF
done
install -d -o vmail -g vmail -m 0750 /var/mail/vhosts
doveconf -n >/dev/null
exec /usr/sbin/dovecot -F
