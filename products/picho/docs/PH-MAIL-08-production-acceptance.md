# PH-MAIL-08 — Production acceptance runbook

## Status and scope

**Not production-qualified.** This runbook defines the evidence required before Picho Mail can be enabled for customers. The control-plane mailbox, DNS, DKIM, provisioning queue, and console foundations do not constitute a working mail service. Do not set `PICHO_MAIL_SERVICE_ENABLED=true` or start customer provisioning against an unqualified adapter.

This milestone requires a separately operated mail host or cluster. It is intentionally independent of the Picho Hosting web tier; no mail VPS or public mail ingress is provisioned by this repository change.

## Operator preflight tooling

Before starting the isolated mail profile, run the read-only host preflight from the deploy directory:

```bash
cd products/picho/deploy
bash -n mail-production-preflight.sh
./mail-production-preflight.sh
```

The script requires the deployment `.env`, Docker Compose, OpenSSL, and DNS utilities. It checks that mail remains disabled, required secrets are non-placeholder values with the expected structure, mail and adapter certificate/key pairs match and cover their configured hostnames, certificates have more than 30 days remaining, the canonical mail hostname has an IPv4 A record with matching PTR, and both normal and mail-profile Compose configurations render. It never prints secret values and never starts a container or changes DNS/firewall state.

A successful preflight is only a host-configuration gate. It does not prove certificate-chain trust from the running containers, SMTP/IMAP behavior, mailbox authentication, external delivery, SPF/DKIM/DMARC alignment, abuse controls, or backup restoration. Those still require the runtime evidence below. The mail host and adapter certificates must also chain to trusted CAs in the actual service containers.


## Required architecture

- Postfix provides inbound SMTP and authenticated outbound submission.
- Dovecot provides IMAP over TLS and SQL-backed mailbox authentication using stored SHA512-CRYPT (`$6$`) hashes. PH-MAIL-02 supplies the isolated Dovecot service and SQL integration; it is not live-service qualification.
- Rspamd provides spam filtering and policy enforcement; DKIM signing must use domain keys installed by the adapter.
- PH-MAIL-03 provides a private HTTPS adapter, reachable only from the Picho mail-provisioner worker over the isolated mail bridge.
- Roundcube (or another separately qualified webmail client) is optional and must be deployed behind HTTPS with its own authentication/session security review.
- PostgreSQL remains the control-plane source of truth. The adapter is idempotent and reconciles mail-server state without database or Docker-socket access.

## PH-MAIL-06 — Operator operations and abuse controls

**Implementation status: operator console/API, complaint triage, initial submission limits and provisioning-queue alerts implemented; CI and live-host qualification required.**

- Operators can record provider feedback-loop, customer and external-provider abuse reports against tenant-scoped domains/mailboxes, triage them, and record resolution notes.
- Authenticated SMTP submission has initial Postfix anvil connection/message/recipient limits per source IP. These are not per-mailbox quotas and require tuning against production traffic.
- An opt-in mail operations worker monitors provisioning backlog, dead-letter jobs and expired leases. It deduplicates alerts, resolves recovered conditions and sends metadata-only emails through the configured platform SMTP relay with bounded retries.
- The operator console exposes complaint and alert workflows, including acknowledgement and notification retry.
- The worker does not inspect the Postfix SMTP delivery queue. MTA queue depth, deferred delivery, disk pressure and host-level alerting remain mandatory PH-MAIL-08 acceptance items.

## PH-MAIL-05 — Rspamd filtering and DKIM signing

**Implementation status: isolated service, Postfix milter wiring and adapter-managed DKIM maps implemented; runtime acceptance pending.**

- Rspamd is opt-in under the Compose `mail` profile and joins only the private mail bridge. It has no published host ports and its DKIM volume is read-only.
- Postfix routes SMTP and non-SMTP mail through Rspamd. The milter default action is `tempfail`, so mail is deferred if policy scanning/signing is unavailable rather than bypassing the scanner.
- Rspamd applies initial spam actions: add headers at score 6 and reject at score 15. These thresholds require validation against representative traffic before production use.
- DKIM signing is restricted to authenticated outbound submission; inbound messages are not re-signed. Per-domain selector and path maps are atomically maintained by the adapter alongside each installed key.
- Runtime acceptance must verify scanner reachability/isolation, exact-domain key selection, outbound signatures at independent receivers, inbound spam handling, false-positive behavior, fail-closed deferral, retries and restart recovery.

## PH-MAIL-03 — Private HTTPS provisioning adapter

**Implementation status: adapter code and isolated service implemented; runtime acceptance pending.**

- Worker requests use HTTPS, bearer authentication, HMAC-SHA256 signatures bound to the timestamp, HTTP method, request path and body, timestamp freshness checks and idempotency keys.
- The adapter enforces a 5-minute timestamp window, constant-time comparisons, a 1 MiB request limit and idempotency conflict detection.
- The adapter has no PostgreSQL or Docker socket access. It maintains Postfix texthash maps using locked, atomic file replacement and stores idempotency records in persistent SQLite.
- Mailbox create/suspend/reactivate/delete and alias operations update the virtual maps. Password and quota changes are sourced directly from the control-plane database, which Dovecot reads.
- DKIM private keys are installed atomically with mode 0640, owned by adapter UID/GID 10001; Rspamd receives supplemental group 10001 and a read-only mount.
- The adapter is opt-in under the Compose `mail` profile and has no published host port. Its TLS certificate must be trusted by the worker and include the configured adapter DNS alias in its SAN.
- Suspend, reactivate and delete requests are enriched by the worker with mailbox identity from tenant-scoped database records.

Runtime acceptance must verify signed requests, replay handling, map permissions, all mailbox lifecycle operations, DKIM key custody, TLS trust and recovery after adapter restart.

## PH-MAIL-02 — Dovecot IMAP, SQL authentication and LMTP

**Implementation status: isolated service and configuration implemented; runtime acceptance pending.**

- IMAPS is exposed internally on TCP/993 only; plaintext IMAP is not enabled and TLS 1.2+ is required. Internal LMTP and SASL remain available only on the private mail bridge.
- Dovecot authenticates full mailbox addresses against PostgreSQL using the existing `picho_mailboxes.password_hash` SHA512-CRYPT values. Only active mailboxes on verified/active domains authenticate. It connects as `picho_mail_auth`, a dedicated read-only role with column-scoped SELECT grants; it does not receive the application database password.
- SQL queries join mailbox and domain on both domain ID and tenant ID, preventing a mailbox from resolving against a domain belonging to another tenant.
- The Dovecot user query maps each mailbox to UID/GID 5000 and a deterministic Maildir path under `/var/mail/vhosts`; the same persistent volume is mounted by Postfix and Dovecot. Per-mailbox quota is sourced from `quota_bytes`.
- LMTP listens on TCP/24 only on the isolated `picho_mail` bridge. Postfix submission SASL uses a shared Unix socket volume with Dovecot; no network auth listener or host port is exposed.
- Dovecot joins `picho_data` only to read the mailbox/domain records from PostgreSQL; it does not join the public web edge. Set `PICHO_MAIL_AUTH_DB_PASSWORD` to a unique high-entropy secret and apply migration `022_mail_auth_readonly_role.sql` with `psql -v mail_auth_password="$PICHO_MAIL_AUTH_DB_PASSWORD"`; do not reuse the application or origin database credentials.
- The service is opt-in under the Compose `mail` profile and requires the same mounted mail TLS certificate/key as Postfix.

Runtime acceptance still needs a disposable database with seeded tenant/domain/mailbox records, valid TLS material, IMAP login/logout, invalid/suspended mailbox rejection, Postfix SASL authentication, LMTP delivery, quota enforcement, and persistence checks.

## PH-MAIL-01 — Postfix SMTP infrastructure

**Implementation status: configuration and isolated Compose service implemented; live SMTP delivery is not yet qualified.**

The opt-in `postfix` service is built from Debian Bookworm and is attached only to the dedicated `picho_mail` network. It does not publish host ports, join the control-plane/database networks, mount the Docker socket, or execute customer-provided commands.

### Listener and relay policy

- TCP/25 accepts inbound SMTP for domains present in the adapter-managed virtual-domain map.
- TCP/587 is authenticated submission only. It requires TLS encryption and Dovecot SASL over the dedicated shared Unix socket `private/dovecot-auth/auth`; no network authentication listener is exposed.
- Unauthenticated relay is denied by `reject_unauth_destination`; trusted networks are limited to loopback. The container network is not treated as an authenticated relay.
- TLS is TLS 1.2 or newer. SMTP reception offers opportunistic TLS; submission requires encryption. The entrypoint refuses to start if the mounted certificate or private key is absent.
- Mail for virtual domains is handed to Dovecot over LMTP at `dovecot:24`. Dovecot stores Maildir data in the shared persistent `picho_mail_vmail` volume.
- Queue data, virtual-mailbox data, TLS material and adapter-managed maps use separate named volumes. The Postfix image seeds the map volume on first mount; Postfix mounts it read-only and the isolated adapter is the only component authorized to update customer map contents.
- Postfix logs to container stdout. The service is isolated from PostgreSQL and the Picho control-plane API.

### Mail map contract

The adapter atomically maintains these files in the `picho_mail_maps` volume:

- `virtual_domains`: one verified domain per line, followed by `OK`.
- `virtual_mailboxes`: full mailbox address followed by a Maildir-relative path under `/var/mail/vhosts`.
- `virtual_aliases`: alias address followed by its destination address.

Use safe temporary-file creation and atomic rename when replacing maps. Do not permit path traversal in mailbox paths. Postfix reads the maps using `texthash`; no database credentials or SQL access are provided to Postfix.

### Isolated validation setup

1. Keep `PICHO_MAIL_SERVICE_ENABLED=false`. Do not add host port mappings or change the public firewall.
2. Create `/etc/picho/mail/tls` on the mail host and install the certificate chain as `fullchain.pem` (mode 0644) and its matching private key as `privkey.pem` (mode 0600). Set `PICHO_MAIL_TLS_DIR=/etc/picho/mail/tls`. The certificate must cover `PICHO_MAIL_HOSTNAME`. The container mounts this directory read-only and refuses to start if either file is absent or the key permissions are broader than 0600. Never place the private key in the repository or a Compose environment variable.
3. Build and inspect the opt-in service without starting public ingress:

   ```bash
   cd products/picho/deploy
   docker compose build postfix
   docker compose --profile mail config --quiet
   docker compose --profile mail run --rm --no-deps postfix postfix -n
   ```

4. Start Postfix only on an isolated qualification host after the TLS volume has been populated:

   ```bash
   docker compose --profile mail up -d postfix mail-adapter rspamd dovecot mail-provisioner-worker
   docker compose --profile mail logs --tail=100 postfix
   docker compose --profile mail exec postfix postfix status
   ```

5. Do not expose TCP/25 or TCP/587 publicly as part of this milestone. Public ingress requires a separate operator-approved network/firewall change after Dovecot, Rspamd, adapter and security acceptance.

### Current limitations

- Dovecot SASL and LMTP endpoints are implemented in PH-MAIL-02. They still require isolated runtime, authentication, IMAP, LMTP, and delivery acceptance before customer use.
- Rspamd milter integration is implemented in PH-MAIL-05: private milter service, Postfix inbound/outbound scanning, authenticated-only DKIM signing, adapter-maintained selector/path maps, and fail-closed temporary deferral. Runtime configuration, delivery, false-positive, and recovery acceptance remain pending.
- The virtual maps start empty. PH-MAIL-03 populates them from the existing durable queue when configured and started on an isolated host.
- No public port mapping, DNS change, firewall change, certificate issuance, production deployment or customer mail activation is performed here.

## Pre-enable configuration checklist

1. Allocate a stable public mail IP and confirm provider policy permits inbound SMTP and outbound TCP/25. Obtain matching reverse DNS/PTR control.
2. Choose the canonical mail hostname and set `PICHO_MAIL_HOSTNAME` to it. Its A/AAAA records must resolve to the mail host, and its PTR must resolve back to the same hostname.
3. Configure `PICHO_MAIL_DKIM_SELECTOR` consistently in the control plane, adapter, and signing service.
4. Generate unique high-entropy adapter bearer/HMAC credentials. Store them only in the deployment secret store as `PICHO_MAIL_PROVISIONER_TOKEN`; never commit them or place them in logs.
5. Generate a random 32-byte URL-safe base64 key for `PICHO_MAIL_DKIM_ENCRYPTION_KEY`. Use the same key for the API and worker. Back it up securely outside the database. Losing it makes encrypted private DKIM keys unrecoverable.
6. Set `PICHO_MAIL_PROVISIONER_URL` to the trusted adapter's HTTPS endpoint. The worker rejects non-HTTPS URLs and URLs containing embedded credentials, query strings, or fragments.
7. Keep the Compose `mail` profile disabled until the adapter, DNS, mail daemons, monitoring, and firewall have passed their isolated qualification.
8. Do not advertise IMAP/SMTP client settings or set `PICHO_MAIL_SERVICE_ENABLED=true` until the service endpoints are live and tested.

## DNS readiness per customer domain

Publish and verify all of the following before creating mailboxes:

- Ownership TXT challenge at `_picho-mail-verification.<domain>`, using the exact value returned by the customer console.
- MX record pointing to the configured canonical mail hostname.
- SPF TXT record authorizing only the intended outbound infrastructure and any explicitly approved senders. Publish one SPF policy record, not multiple competing records.
- DKIM TXT record at `<selector>._domainkey.<domain>` containing the exact public key generated by Picho.
- DMARC TXT record at `_dmarc.<domain>`. Begin with a monitored reporting policy, then tighten enforcement after legitimate senders are inventoried and aligned.

Confirm DNS from independent resolvers. A green control-plane DNS check is necessary but does not prove SMTP reachability, authentication, or deliverability.

## Security and operational acceptance

- [ ] Adapter validates HTTPS transport, bearer token, HMAC-SHA256 signature, timestamp freshness, constant-time signature comparison, and idempotency key.
- [ ] Adapter rejects malformed requests, unknown actions, invalid quotas, cross-tenant/resource mismatches, and unsafe mailbox/domain identifiers.
- [ ] Adapter returns success only after durable server-side change; retries of the same idempotency key do not duplicate side effects.
- [ ] Adapter never logs credentials, password hashes, DKIM private keys, message bodies, or authentication tokens.
- [ ] Postfix is not an open relay; submission requires authenticated TLS. Rate limits, abuse controls, outbound quotas, bounce handling, and account suspension are verified.
- [ ] Dovecot requires TLS for IMAP and uses the expected SHA512-CRYPT scheme. Tenant isolation and mailbox/alias lifecycle changes are tested.
- [ ] Rspamd filtering, DKIM signing, SPF/DMARC alignment, quarantine/rejection policy, and false-positive handling are tested.
- [ ] Firewall exposes only required ports: SMTP 25, submission 587 (and/or 465 if intentionally supported), IMAPS 993, and HTTPS for webmail if deployed. Admin/adapter interfaces are private.
- [ ] TLS certificates renew automatically; certificate expiry and mail queue health are monitored.
- [ ] Monitoring alerts on queue growth, deferred/rejected mail, disk pressure, authentication abuse, service failure, certificate expiry, and adapter dead-letter jobs.
- [ ] Backups cover mailbox data, mail configuration, DKIM private keys, and required metadata. A restore to an isolated host is completed and timed.
- [ ] Retention, abuse response, complaint handling, postmaster/abuse contacts, and customer suspension procedures are documented.

## End-to-end test evidence

Record timestamp, source/destination domains, message ID, result, and sanitized logs for each test. Never attach message contents or secrets to the evidence bundle.

| Test | Required evidence |
|---|---|
| Provision mailbox | Customer action creates durable job; adapter creates mailbox; worker acknowledges; status becomes active |
| Retry/idempotency | Simulated timeout followed by retry creates exactly one mailbox |
| Password change | New credential works; old credential fails; no plaintext password is logged |
| Alias lifecycle | Delivery to alias reaches intended mailbox; cross-tenant alias is rejected |
| Suspension/deletion | Suspended mailbox cannot authenticate; deletion follows documented retention policy |
| Inbound SMTP | External sender delivers to a provisioned mailbox; message is retrievable over IMAPS |
| Outbound submission | Authenticated customer sends to independent external providers; no open relay |
| Authentication | IMAP and SMTP reject invalid credentials and insecure transport |
| DNS/authentication | SPF, DKIM and DMARC pass alignment checks at independent receivers |
| Deliverability | Messages reach test inboxes at multiple providers without unexpected spam/rejection |
| Bounce/abuse | Invalid recipient, rate limit, complaint and outbound abuse scenarios are handled safely |
| Backup/restore | Mailbox data and DKIM keys restore successfully; restored service passes send/receive tests |
| Webmail | If enabled, login, logout, session expiry, CSRF protection and mailbox access pass review |

## Release gate

The operator must attach the completed checklist, sanitized test evidence, backup/restore result, monitoring proof, and security review to the release record. Enable customer-facing mail only after every mandatory item passes and the operator explicitly approves the production change.

Until then, Picho Hosting may be deployed independently, while Picho Mail remains a disabled, unqualified capability.
