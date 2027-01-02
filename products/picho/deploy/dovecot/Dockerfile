FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive

RUN printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d \
    && apt-get update \
    && apt-get install -y --no-install-recommends dovecot-core dovecot-imapd dovecot-lmtpd dovecot-pgsql ca-certificates openssl \
    && rm -f /usr/sbin/policy-rc.d \
    && (getent group vmail >/dev/null || groupadd --system --gid 5000 vmail) \
    && (getent passwd vmail >/dev/null || useradd --system --uid 5000 --gid 5000 --home-dir /var/mail/vhosts --shell /usr/sbin/nologin vmail) \
    && rm -rf /var/lib/apt/lists/*

COPY dovecot.conf /etc/dovecot/dovecot.conf
COPY dovecot-sql.conf.ext /etc/dovecot/dovecot-sql.conf.ext
COPY picho-entrypoint.sh /usr/local/sbin/picho-dovecot-entrypoint

RUN chmod 0600 /etc/dovecot/dovecot-sql.conf.ext \
    && chmod 0755 /usr/local/sbin/picho-dovecot-entrypoint \
    && install -d -o vmail -g mail -m 0750 /var/mail/vhosts /run/picho-mail/tls

EXPOSE 993 24
ENTRYPOINT ["/usr/local/sbin/picho-dovecot-entrypoint"]
