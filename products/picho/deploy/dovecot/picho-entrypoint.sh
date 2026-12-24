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

install -d -o root -g root -m 0755 /run/dovecot\ninstall -d -o vmail -g vmail -m 0750 /var/mail/vhosts
doveconf -n >/dev/null
exec /usr/sbin/dovecot -F
