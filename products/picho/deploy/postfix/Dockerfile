FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive

RUN printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d \
    && echo "postfix postfix/mailname string localhost" | debconf-set-selections \
    && echo "postfix postfix/main_mailer_type select No configuration" | debconf-set-selections \
    && apt-get update \
    && apt-get install -y --no-install-recommends postfix ca-certificates libsasl2-modules openssl \
    && rm -f /usr/sbin/policy-rc.d \
    && groupadd --gid 5000 vmail \
    && usermod -a -G vmail postfix \
    && rm -rf /var/lib/apt/lists/*

COPY main.cf /etc/postfix/main.cf
COPY master.cf /etc/postfix/master.cf
COPY picho-entrypoint.sh /usr/local/sbin/picho-postfix-entrypoint

RUN mkdir -p /etc/postfix/maps /run/picho-mail/tls /var/mail/vhosts /var/spool/postfix/private \
    && touch /etc/postfix/maps/virtual_domains /etc/postfix/maps/virtual_mailboxes /etc/postfix/maps/virtual_aliases \
    && chmod 0644 /etc/postfix/main.cf /etc/postfix/master.cf /etc/postfix/maps/* \
    && chmod 0755 /usr/local/sbin/picho-postfix-entrypoint

EXPOSE 25 587
ENTRYPOINT ["/usr/local/sbin/picho-postfix-entrypoint"]
