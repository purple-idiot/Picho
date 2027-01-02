#!/bin/sh
set -eu

# Postfix must own its writable state and private queue directories. The
# Dovecot SASL socket is a shared volume: keep it Postfix-owned while granting
# the vmail group (which the postfix account belongs to) write access.
install -d -o postfix -g postfix -m 0755 /var/lib/postfix
install -d -o postfix -g postfix -m 0750 /var/spool/postfix/private
install -d -o postfix -g vmail -m 0770 /var/spool/postfix/private/dovecot-auth
for map in virtual_domains virtual_mailboxes virtual_aliases; do
  test -f "/etc/postfix/maps/$map" || {
    echo "picho-postfix: missing map file $map" >&2
    exit 1
  }
done

# Optional authenticated outbound smarthost. Credentials are supplied through
# the protected deploy/.env file, written only to a root-readable Postfix map,
# and never included in command arguments or logs.
relay_host="${PICHO_POSTFIX_RELAY_HOST:-}"
relay_username="${PICHO_POSTFIX_RELAY_USERNAME:-}"
relay_password="${PICHO_POSTFIX_RELAY_PASSWORD:-}"
relay_port="${PICHO_POSTFIX_RELAY_PORT:-587}"
relay_mode="${PICHO_POSTFIX_RELAY_MODE:-starttls}"
config_dir="/run/picho-mail/config"
sasl_dir="/run/picho-mail/sasl"
install -d -m 0755 "$config_dir" "$sasl_dir"
# SNI certificates are tenant-specific. This self-signed fallback is
# deliberately non-public and is used only by clients that omit TLS SNI.
if [ ! -s "$config_dir/default-fullchain.pem" ] || [ ! -s "$config_dir/default-privkey.pem" ]; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
    -subj "/CN=picho-mail.invalid" \
    -addext "subjectAltName=DNS:picho-mail.invalid" \
    -keyout "$config_dir/default-privkey.pem" \
    -out "$config_dir/default-fullchain.pem" >/dev/null 2>&1
  chmod 0600 "$config_dir/default-privkey.pem"
  chmod 0644 "$config_dir/default-fullchain.pem"
fi
cp /etc/postfix/main.cf /etc/postfix/master.cf "$config_dir/"

# Build Postfix's SNI map from the shared, read-only per-customer certificate
# store. Directory names are exact client-facing hostnames (mail.customer.tld).
sni_map="$config_dir/tls_server_sni"
: > "$sni_map"
for cert_dir in /run/picho-mail/certs/*; do
  [ -d "$cert_dir" ] || continue
  hostname="${cert_dir##*/}"
  case "$hostname" in
    ''|*[!A-Za-z0-9.-]*|.*|*.) echo "picho-postfix: invalid certificate hostname directory" >&2; exit 1 ;;
  esac
  cert="$cert_dir/fullchain.pem"
  key="$cert_dir/privkey.pem"
  test -s "$cert" && test -s "$key" || {
    echo "picho-postfix: incomplete certificate pair for $hostname" >&2
    exit 1
  }
  openssl x509 -in "$cert" -noout -checkhost "$hostname" >/dev/null 2>&1 || {
    echo "picho-postfix: certificate does not cover $hostname" >&2
    exit 1
  }
  key_mode="$(stat -c "%a" "$key")"
  case "$key_mode" in 400|600) ;; *) echo "picho-postfix: invalid private-key mode for $hostname" >&2; exit 1 ;; esac
  printf '%s %s,%s\n' "$hostname" "$cert" "$key" >> "$sni_map"
done
if [ -s "$sni_map" ]; then
  postmap "hash:$sni_map"
  postconf -c "$config_dir" -e "tls_server_sni_maps = hash:$sni_map"
fi

if [ -n "$relay_host$relay_username$relay_password" ]; then
  if [ -z "$relay_host" ] || [ -z "$relay_username" ] || [ -z "$relay_password" ]; then
    echo "picho-postfix: relay host, username and password must all be configured" >&2
    exit 1
  fi
  case "$relay_host" in
    *[!A-Za-z0-9.-]*|.*|*.) echo "picho-postfix: invalid relay hostname" >&2; exit 1 ;;
  esac
  case "$relay_port" in
    ''|*[!0-9]*) echo "picho-postfix: relay port must be numeric" >&2; exit 1 ;;
  esac
  if [ "$relay_port" -lt 1 ] || [ "$relay_port" -gt 65535 ]; then
    echo "picho-postfix: relay port is outside the valid range" >&2
    exit 1
  fi
  case "$relay_mode" in
    starttls)
      if [ "$relay_port" != "587" ]; then
        echo "picho-postfix: STARTTLS relay mode requires port 587" >&2
        exit 1
      fi
      postconf -c "$config_dir" -e "smtp_tls_wrappermode = no"
      ;;
    tls)
      if [ "$relay_port" != "465" ]; then
        echo "picho-postfix: implicit TLS relay mode requires port 465" >&2
        exit 1
      fi
      postconf -c "$config_dir" -e "smtp_tls_wrappermode = yes"
      ;;
    *)
      echo "picho-postfix: relay mode must be starttls or tls" >&2
      exit 1
      ;;
  esac
  case "$relay_username$relay_password" in
    *'
'*) echo "picho-postfix: relay credentials must not contain newline characters" >&2; exit 1 ;;
  esac
  case "$relay_username" in
    *[[:space:]:]*) echo "picho-postfix: relay username contains unsupported characters" >&2; exit 1 ;;
  esac

  umask 077
  printf '[%s]:%s %s:%s\n' "$relay_host" "$relay_port" "$relay_username" "$relay_password" > "$sasl_dir/sasl_passwd"
  chmod 0600 "$sasl_dir/sasl_passwd"
  postmap hash:"$sasl_dir/sasl_passwd"
  chmod 0600 "$sasl_dir/sasl_passwd" "$sasl_dir/sasl_passwd.db"
  postconf -c "$config_dir" -e "relayhost = [$relay_host]:$relay_port"
  postconf -c "$config_dir" -e "smtp_sasl_auth_enable = yes"
  postconf -c "$config_dir" -e "smtp_sasl_password_maps = hash:$sasl_dir/sasl_passwd"
  postconf -c "$config_dir" -e "smtp_sasl_security_options = noanonymous"
  postconf -c "$config_dir" -e "smtp_sasl_tls_security_options = noanonymous"
  postconf -c "$config_dir" -e "smtp_tls_security_level = verify"
  postconf -c "$config_dir" -e "smtp_tls_CApath = /etc/ssl/certs"
  echo "picho-postfix: authenticated outbound relay configured (credentials withheld)"
else
  echo "picho-postfix: no outbound relay configured; direct MX delivery remains selected"
fi

postfix -c "$config_dir" check
exec /usr/sbin/postfix -c "$config_dir" start-fg
