#!/usr/bin/env bash
set -euo pipefail

# Isolated PH-MAIL-05 runtime smoke test. No host ports or external mail delivery.
repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"
config_dir="$repo_root/products/picho/deploy/rspamd/local.d"
work_dir="$(mktemp -d)"
network="picho-rspamd-runtime-$RANDOM"
container="picho-rspamd-runtime-$RANDOM"
cleanup() {
  docker rm -f "$container" >/dev/null 2>&1 || true
  docker network rm "$network" >/dev/null 2>&1 || true
  rm -rf "$work_dir"
}
trap cleanup EXIT

mkdir -p "$work_dir/dkim"
openssl genrsa -out "$work_dir/dkim/runtime.example.test.picho.key" 2048 >/dev/null 2>&1
chmod 0640 "$work_dir/dkim/runtime.example.test.picho.key"
# Match the numeric ownership used by the production adapter. The CI runner
# is unprivileged, so a short-lived root helper adjusts this test-only fixture.
docker run --rm --user 0:0 \
  --mount "type=bind,src=$work_dir/dkim,dst=/keys" \
  alpine:3.20 chown 10001:10001 /keys/runtime.example.test.picho.key
printf 'runtime.example.test picho\n' > "$work_dir/dkim/selector.map"
printf 'runtime.example.test %s\n' '/var/lib/rspamd/dkim/runtime.example.test.picho.key' > "$work_dir/dkim/path.map"
chmod 0644 "$work_dir/dkim/selector.map" "$work_dir/dkim/path.map"

cat > "$work_dir/message.eml" <<'MAIL'
From: sender@runtime.example.test
To: recipient@example.net
Subject: Picho Rspamd isolated runtime smoke test
Date: Tue, 23 Dec 2026 00:00:00 +0000
Message-ID: <picho-rspamd-runtime@example.test>
MIME-Version: 1.0
Content-Type: text/plain; charset=utf-8

This message is a local-only runtime scanner smoke test.
MAIL


docker network create "$network" >/dev/null
docker run -d --name "$container" --network "$network" --read-only \
  --group-add 10001 \
  --tmpfs /run --tmpfs /tmp --tmpfs /var/log/rspamd \
  --mount "type=bind,src=$config_dir,dst=/etc/rspamd/local.d,readonly" \
  --mount "type=bind,src=$work_dir/dkim,dst=/var/lib/rspamd/dkim,readonly" \
  --mount "type=bind,src=$work_dir,dst=/tmp/picho-test,readonly" \
  rspamd/rspamd:3.11 >/dev/null

ready=0
for _ in $(seq 1 30); do
  if docker exec "$container" rspamc -h 127.0.0.1:11334 stat >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
test "$ready" -eq 1

# Confirm the actual milter listener is reachable from its private Docker network.
python - "$container" "$network" <<'PY'
import socket
import subprocess
import sys

container, network = sys.argv[1:]
ip = subprocess.check_output(
    ["docker", "inspect", "-f", "{{(index .NetworkSettings.Networks \"" + network + "\").IPAddress}}", container],
    text=True,
).strip()
with socket.create_connection((ip, 11332), timeout=5):
    pass
print("Rspamd milter listener reachable on private test network")
PY

# The daemon must be able to read the adapter-style key through group 10001,
# while the read-only mount must prevent writes.
docker exec "$container" sh -ec '
  test -r /var/lib/rspamd/dkim/runtime.example.test.picho.key
  test ! -w /var/lib/rspamd/dkim/runtime.example.test.picho.key
  test -s /var/lib/rspamd/dkim/selector.map
  test -s /var/lib/rspamd/dkim/path.map
'


# Feed the message on stdin; rspamc reads stdin when no file argument is supplied.
docker exec -i "$container" rspamc -h 127.0.0.1:11334 < "$work_dir/message.eml"
echo "PH-MAIL-05 Rspamd runtime smoke test passed"
