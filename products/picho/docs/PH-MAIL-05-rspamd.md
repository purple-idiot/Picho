# PH-MAIL-05 — Rspamd filtering and DKIM signing

## Status

**Integration code and automated isolated runtime smoke test added; full mail-flow acceptance pending.** Rspamd is an opt-in private service on the mail bridge. This change does not enable public mail ingress or activate customer mail.

## Runtime topology

- Postfix sends inbound SMTP and authenticated submission traffic to the Rspamd milter at `rspamd:11332`.
- Postfix also invokes the same milter for non-SMTP originated mail.
- Rspamd has no published host port and joins only `picho_mail`. Its controller and normal worker are not exposed to other Compose networks.
- The Rspamd service is started after the private provisioning adapter has initialized the shared DKIM map files.
- Postfix uses `milter_default_action = tempfail`: if the scanner is unavailable, SMTP is temporarily deferred rather than silently bypassing filtering/signing.
- The scanner's DKIM volume is mounted read-only.

## Inbound spam policy

The Rspamd milter evaluates inbound messages and applies these initial actions:

- Score 6: add spam headers for downstream handling.
- Score 15: reject the message.
- Other Rspamd default symbols and scores remain enabled; tune thresholds only after collecting representative test traffic and measuring false positives.

The initial policy intentionally does not silently discard or quarantine messages. A future quarantine workflow requires a customer-visible retention/release mechanism and operational abuse procedures.

## Outbound DKIM signing

- DKIM signing is enabled only for authenticated SMTP submissions.
- Inbound mail is never re-signed.
- The header From domain is used, with exact-domain matching (no eSLD normalization) so hosted subdomains do not share another domain's key.
- Rspamd uses the adapter-maintained `selector.map` and `path.map` files. Each domain maps to its own selector and private-key path.
- The adapter writes maps with atomic replacement and newline-delimited entries. The private key remains mode 0640, owned by adapter UID/GID 10001; Rspamd receives supplemental group 10001 to read it. The Rspamd key volume is read-only.
- The API and adapter continue to keep private keys out of customer responses and logs.

The Rspamd fallback selector is `picho`, but fallback is disabled. For provisioned domains, the adapter-generated selector map is authoritative and carries the selector selected by `PICHO_MAIL_DKIM_SELECTOR` at key generation time.

## Startup ordering and failure behavior

1. Postfix starts with no public host ports and validates its TLS material.
2. The private adapter starts after Postfix is healthy, initializes empty DKIM selector/path maps, and serves its private HTTPS API.
3. Rspamd starts after the adapter is healthy and mounts the same DKIM volume read-only.
4. Mail remains deferred by Postfix if the milter is not reachable.

The adapter does not receive Rspamd's controller socket, Postfix does not receive DKIM private-key access, and Rspamd has no PostgreSQL or Docker-socket access.

## Configuration files

- `deploy/rspamd/local.d/worker-proxy.inc`: private milter listener.
- `deploy/rspamd/local.d/dkim_signing.conf`: authenticated outbound signing and per-domain selector/path maps.
- `deploy/rspamd/local.d/actions.conf`: initial add-header and reject thresholds.
- `deploy/postfix/main.cf`: inbound/outbound milter wiring and fail-closed behavior.
- `control-plane/app/mail_adapter.py`: atomic DKIM map publication alongside installed keys.
- `control-plane/mail-adapter-entrypoint.sh`: initializes map files before Rspamd starts.

## Verification

Automated checks cover:

- Postfix milter wiring for SMTP and non-SMTP mail.
- Fail-closed behavior when Rspamd is unavailable.
- Private, opt-in Rspamd Compose service and read-only DKIM volume.
- Rspamd authenticated-only signing policy and exact-domain mapping.
- Adapter-created selector/path map content and key permissions.
- Startup ordering that ensures map files exist before Rspamd loads its configuration.

## Runtime acceptance still required

- Run `rspamadm configtest` against the exact deployed image and mounted configuration.
- Confirm Rspamd's milter listener is reachable only on the mail bridge.
- Submit authenticated outbound mail for two different customer domains and verify each message has the correct DKIM selector/domain signature.
- Verify external DKIM validation after DNS propagation; confirm SPF and DMARC alignment at independent receivers.
- Send representative clean, spam, malformed and oversized test messages through inbound SMTP; verify headers, reject actions, queue behavior and false-positive rates.
- Stop Rspamd during an isolated test and confirm Postfix returns temporary failure rather than accepting unscanned mail; restore Rspamd and confirm queued retries complete.
- Confirm adapter-written keys are readable by Rspamd's runtime user through supplemental group 10001, but are not writable by Rspamd.
- Test restart, map reload, key persistence, backup/restore, queue growth alerts and abuse controls.

Keep `PICHO_MAIL_SERVICE_ENABLED=false`, the Compose `mail` profile disabled and public SMTP/IMAP ports closed until PH-MAIL-08 acceptance is signed off.
