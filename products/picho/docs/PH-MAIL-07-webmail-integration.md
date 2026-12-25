# PH-MAIL-07 — Roundcube webmail integration

## Scope and safety boundary

This adds a deployable Roundcube integration to the isolated Picho Mail Compose profile. It does not enable mail, publish SMTP/IMAP ports, deploy the mail profile, or qualify production delivery. Keep `PICHO_MAIL_SERVICE_ENABLED=false` and do not start the `mail` profile on the production hosting VPS until PH-MAIL-08 is approved.

## Configuration

- `PICHO_MAIL_HOSTNAME`: canonical mail hostname covered by the trusted Dovecot and Postfix TLS certificate.
- `PICHO_WEBMAIL_HOSTNAME`: dedicated webmail hostname, e.g. `webmail.example.com`.
- `PICHO_WEBMAIL_URL`: exactly `https://<PICHO_WEBMAIL_HOSTNAME>`. API and Caddy authorization reject mismatched hosts, non-HTTPS URLs, credentials, paths, query strings and fragments.
- `PICHO_ROUNDCUBE_DES_KEY`: exactly 24 cryptographically random characters. Protect and back it up as a secret; rotating it invalidates existing encrypted session data.

Roundcube uses its own persistent SQLite volume. It receives no Picho PostgreSQL credentials, mail adapter access, Docker socket or mailbox storage.

## Network and routing

- Roundcube joins only the private webmail network and isolated mail network.
- Caddy joins the private webmail network but not the mail network; it cannot directly reach Postfix or Dovecot. It uses fixed address `10.254.240.2`, the only trusted proxy address in Roundcube; reserve the `10.254.240.0/24` subnet for this network.
- Caddy's on-demand TLS authorization permits the configured webmail hostname only when `PICHO_MAIL_SERVICE_ENABLED=true` and the HTTPS URL matches.
- Roundcube has no host-published ports. Public webmail is HTTPS through Caddy only; SMTP/IMAP remain unexposed by Compose. Roundcube trusts forwarded HTTPS/client headers only from Caddy's fixed private address, uses secure session cookies and rejects unconfigured host headers.
- With mail disabled, the webmail hostname is denied certificate authorization, even if it matches a customer website hostname.

## Isolated qualification

1. Keep SMTP/IMAP firewall ingress closed and `PICHO_MAIL_SERVICE_ENABLED=false`.
2. Configure and qualify adapter, Dovecot, Postfix, Rspamd, DNS and TLS prerequisites in the PH-MAIL-08 runbook.
3. Set the webmail hostname, matching HTTPS URL and 24-character Roundcube key.
4. Run `docker compose config --quiet` and `docker compose --profile mail config --quiet`.
5. On a dedicated isolated qualification host, start the complete opt-in mail stack with `docker compose --profile mail up -d`. Confirm Roundcube is healthy and verify it has no host-published ports.
6. Only after isolated mail services are accepted, set `PICHO_MAIL_SERVICE_ENABLED=true` and test Caddy routing. Do not enable customer mail until PH-MAIL-08 approval.

## Acceptance checklist

- [ ] Image is scanned and pinned to an approved digest before production.
- [ ] Roundcube authenticates only against configured Dovecot IMAPS; arbitrary IMAP hosts cannot be supplied at login.
- [ ] Dovecot certificate chain and hostname verification succeed from Roundcube.
- [ ] SMTP submission uses STARTTLS, certificate verification, mailbox credentials and authenticated-only Postfix submission.
- [ ] Invalid credentials, suspended mailboxes/domains and cross-tenant attempts fail.
- [ ] Caddy issues a certificate only for the configured hostname when mail is enabled and URL/hostname match.
- [ ] HTTP redirects to HTTPS; secure cookies, CSRF protections, logout and session expiry pass.
- [ ] Attachments, upload limits, MIME handling, content security and remote-content protections are reviewed.
- [ ] SQLite persistence, backup, restore and upgrade procedures pass.
- [ ] Abuse controls, queue monitoring and security review pass the PH-MAIL-08 release gate.

## Qualification status

Repository deployment/routing integration and unit checks are included. Compose syntax/CI does not prove live IMAP/SMTP connectivity, webmail authentication, delivery, backup/restore or production readiness.
