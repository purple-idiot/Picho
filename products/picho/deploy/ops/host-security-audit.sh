#!/usr/bin/env bash
# Read-only production host security and capacity audit. Does not change host state.
set -Eeuo pipefail

if [[ "${1:-}" == "--help" ]]; then
  cat <<'HELP'
Usage: sudo bash ./ops/host-security-audit.sh

Read-only PH-06.3 production-host checks:
  - Ubuntu Server 24.04
  - Docker Engine and Compose availability
  - UFW active with inbound default deny
  - SSH effective configuration: keys enabled, password auth disabled,
    and root password login disabled
  - NTP synchronization
  - available disk and memory
  - public listeners on ports 5432 and 8000 are forbidden

This audit cannot inspect cloud security groups, external DNS, provider ACLs,
ACME issuance or reachability from the public internet.
HELP
  exit 0
fi
if [[ $# -ne 0 ]]; then
  echo "Unexpected arguments. Use --help." >&2
  exit 2
fi

failures=0
warnings=0
fail() { echo "FAIL: $*" >&2; failures=$((failures + 1)); }
pass() { echo "PASS: $*"; }
warn() { echo "WARN: $*" >&2; warnings=$((warnings + 1)); }

for command_name in awk grep df free ss timedatectl ufw docker; do
  if ! command -v "$command_name" >/dev/null 2>&1; then
    fail "required host command '$command_name' is unavailable"
  fi
done
if [[ "$failures" -gt 0 ]]; then
  echo "$failures prerequisite check(s) failed; remaining checks skipped." >&2
  exit 1
fi

if [[ ! -r /etc/os-release ]]; then
  fail "cannot read /etc/os-release"
else
  # shellcheck disable=SC1091
  . /etc/os-release
  if [[ "${ID:-}" == "ubuntu" && "${VERSION_ID:-}" == "24.04" ]]; then
    pass "Ubuntu Server 24.04 detected"
  else
    fail "expected Ubuntu 24.04; detected ${PRETTY_NAME:-unknown}"
  fi
fi

if docker info >/dev/null 2>&1; then pass "Docker Engine is reachable"; else fail "Docker Engine is not reachable for this operator"; fi
if docker compose version >/dev/null 2>&1; then pass "Docker Compose plugin is available"; else fail "Docker Compose plugin is unavailable"; fi

ufw_status="$(ufw status verbose 2>&1 || true)"
if grep -q '^Status: active' <<<"$ufw_status"; then
  pass "UFW firewall is active"
  if grep -Eiq '^Default: deny \(incoming\)' <<<"$ufw_status"; then
    pass "UFW default inbound policy is deny"
  else
    fail "UFW default inbound policy is not deny"
  fi
else
  fail "UFW is not active; configure and verify host firewall before public exposure"
fi

if command -v sshd >/dev/null 2>&1; then
  ssh_config="$(sshd -T 2>/dev/null || true)"
  if [[ -z "$ssh_config" ]]; then
    fail "cannot read effective sshd configuration"
  else
    if grep -qx 'passwordauthentication no' <<<"$ssh_config"; then pass "SSH password authentication is disabled"; else fail "SSH password authentication is enabled"; fi
    if grep -Eq '^permitrootlogin (no|prohibit-password|without-password)$' <<<"$ssh_config"; then pass "SSH root password login is disabled"; else fail "SSH root login policy is unsafe"; fi
    if grep -qx 'pubkeyauthentication yes' <<<"$ssh_config"; then pass "SSH public-key authentication is enabled"; else fail "SSH public-key authentication is not enabled"; fi
  fi
else
  fail "OpenSSH server (sshd) is not installed; operator access cannot be audited"
fi

ntp="$(timedatectl show -p NTPSynchronized --value 2>/dev/null || true)"
if [[ "$ntp" == "yes" ]]; then pass "host clock is NTP synchronized"; else fail "host clock is not confirmed NTP synchronized"; fi

min_disk_pct="$min_disk_pct"
min_memory_mb="$min_memory_mb"
if [[ ! "$min_disk_pct" =~ ^[0-9]+$ || ! "$min_memory_mb" =~ ^[0-9]+$ ]]; then
  fail "disk and memory thresholds must be non-negative integers"
  exit 2
fi

disk_available_pct="$(df -P / | awk 'NR==2 {gsub("%","",$5); print 100-$5}')"
if [[ "$disk_available_pct" =~ ^[0-9]+$ ]] && (( disk_available_pct >= ${PICHO_MIN_DISK_AVAILABLE_PCT:-15} )); then
  pass "root filesystem has ${disk_available_pct}% available"
else
  fail "root filesystem has insufficient or unknown free space (${disk_available_pct:-unknown}%)"
fi

memory_available_mb="$(free -m | awk '/^Mem:/ {print $7}')"
if [[ "$memory_available_mb" =~ ^[0-9]+$ ]] && (( memory_available_mb >= ${PICHO_MIN_MEMORY_AVAILABLE_MB:-1024} )); then
  pass "host has ${memory_available_mb} MiB available memory"
else
  fail "host has insufficient or unknown available memory (${memory_available_mb:-unknown} MiB)"
fi

listeners="$(ss -H -lnt 2>/dev/null || true)"
if grep -Eq '(^|[[:space:]])(0\.0\.0\.0|\*|\[::\]):(5432|8000)([[:space:]]|$)' <<<"$listeners"; then
  fail "PostgreSQL or the control-plane API is bound to a public/wildcard TCP listener"
else
  pass "no wildcard TCP listener detected on PostgreSQL/API ports 5432 and 8000"
fi

echo "Host security audit: $failures failure(s), $warnings warning(s)."
if (( failures > 0 )); then
  echo "Do not expose Picho publicly until every failure is resolved and provider-side controls are independently reviewed." >&2
  exit 1
fi
echo "Host audit passed. This does not prove cloud firewall, DNS, TLS or production acceptance."
