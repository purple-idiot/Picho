#!/bin/sh
set -eu

install -d -o root -g root -m 0755 /var/lib/postfix /var/spool/postfix/private
for map in virtual_domains virtual_mailboxes virtual_aliases; do
  test -f "/etc/postfix/maps/$map" || {
    echo "picho-postfix: missing map file $map" >&2
    exit 1
  }
done

# Do not run a mail listener without a mounted certificate and matching private key.
test -s /run/picho-mail/tls/fullchain.pem || {
  echo "picho-postfix: missing /run/picho-mail/tls/fullchain.pem" >&2
  exit 1
}
test -s /run/picho-mail/tls/privkey.pem || {
  echo "picho-postfix: missing /run/picho-mail/tls/privkey.pem" >&2
  exit 1
}
key_mode="$(stat -c "%a" /run/picho-mail/tls/privkey.pem)"
case "$key_mode" in
  400|600) ;;
  *)
    echo "picho-postfix: TLS private key must have mode 0400 or 0600" >&2
    exit 1
    ;;
esac

postfix check
exec /usr/sbin/postfix start-fg
