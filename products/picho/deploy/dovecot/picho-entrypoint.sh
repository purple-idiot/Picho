#!/bin/sh
set -eu

# Generate Dovecot local_name blocks from the same per-domain certificate
# inventory used by Postfix. The directory is ephemeral and rebuilt at startup.
install -d -o root -g root -m 0755 /run/dovecot /run/picho-mail/config
# Non-public fallback for clients that omit SNI. Customer clients receive
# their trusted per-domain certificate from the local_name blocks below.
if [ ! -s /run/picho-mail/config/default-fullchain.pem ] || [ ! -s /run/picho-mail/config/default-privkey.pem ]; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
    -subj "/CN=picho-mail.invalid" \
    -addext "subjectAltName=DNS:picho-mail.invalid" \
    -keyout /run/picho-mail/config/default-privkey.pem \
    -out /run/picho-mail/config/default-fullchain.pem >/dev/null 2>&1
  chmod 0600 /run/picho-mail/config/default-privkey.pem
  chmod 0644 /run/picho-mail/config/default-fullchain.pem
fi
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
