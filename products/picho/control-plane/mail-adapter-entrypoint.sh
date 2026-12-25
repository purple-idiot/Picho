#!/bin/sh
set -eu

for directory in /var/lib/picho-mail/maps /var/lib/picho-mail/state /var/lib/picho-mail/dkim; do
  install -d -o 10001 -g 10001 -m 0750 "$directory"
done

# Seed empty Rspamd selector/path maps before the scanner starts.
for map in selector.map path.map; do
  if [ ! -e "/var/lib/picho-mail/dkim/$map" ]; then
    install -o 10001 -g 10001 -m 0644 /dev/null "/var/lib/picho-mail/dkim/$map"
  fi
done
test -s /run/picho-mail/source-tls/fullchain.pem || {
  echo "picho-mail-adapter: missing TLS certificate" >&2
  exit 1
}
test -s /run/picho-mail/source-tls/privkey.pem || {
  echo "picho-mail-adapter: missing TLS private key" >&2
  exit 1
}
key_mode="$(stat -c "%a" /run/picho-mail/source-tls/privkey.pem)"
case "$key_mode" in
  400|600) ;;
  *)
    echo "picho-mail-adapter: TLS private key must have mode 0400 or 0600" >&2
    exit 1
    ;;
esac
install -d -o 10001 -g 10001 -m 0750 /run/picho-mail/tls
install -o 10001 -g 10001 -m 0644 /run/picho-mail/source-tls/fullchain.pem /run/picho-mail/tls/fullchain.pem
install -o 10001 -g 10001 -m 0400 /run/picho-mail/source-tls/privkey.pem /run/picho-mail/tls/privkey.pem
exec gosu 10001:10001 python -m app.mail_adapter
