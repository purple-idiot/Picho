#!/usr/bin/env bash
set -Eeuo pipefail

if [[ $# -ne 1 ]]; then
  echo "Usage: $0 customer-domain.example" >&2
  exit 2
fi
domain="$1"
if [[ ! "$domain" =~ ^([a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}$ ]]; then
  echo "A valid DNS hostname is required." >&2
  exit 2
fi
if ! command -v curl >/dev/null 2>&1; then
  echo "curl is required." >&2
  exit 2
fi

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
http_code="$(curl --silent --show-error --max-time 20 --output "$tmp/http-body" --dump-header "$tmp/http-headers" --write-out '%{http_code}' "http://$domain/")"
if [[ "$http_code" != "301" && "$http_code" != "308" ]]; then
  echo "FAIL: HTTP request returned $http_code; expected 301 or 308 redirect." >&2
  exit 1
fi
if ! grep -Eiq "^Location: https://$domain/?([[:space:]]*)$" "$tmp/http-headers"; then
  echo "FAIL: HTTP redirect did not target the expected HTTPS hostname." >&2
  exit 1
fi
echo "PASS: HTTP redirects to HTTPS."

https_code="$(curl --silent --show-error --fail --max-time 30 --output "$tmp/https-body" --write-out '%{http_code}' "https://$domain/")"
if [[ "$https_code" != "200" || ! -s "$tmp/https-body" ]]; then
  echo "FAIL: HTTPS returned $https_code or an empty response." >&2
  exit 1
fi
if ! grep -Eiq '<!doctype[[:space:]]+html|<html([[:space:]>])' "$tmp/https-body"; then
  echo "FAIL: HTTPS response does not appear to be an HTML page." >&2
  exit 1
fi
echo "PASS: HTTPS certificate validation, response and HTML root page."
echo "Customer-domain smoke test passed for $domain."
