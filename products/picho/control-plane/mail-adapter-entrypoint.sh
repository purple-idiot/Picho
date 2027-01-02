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
exec gosu 10001:10001 python -m app.mail_adapter
