# Picho

Picho is the web-hosting and business-email brand being developed by Purple Idiot Technologies.

The initial product is **Picho Hosting**. Business email is a later product milestone.

## Current implementation

### PH-01 — VPS foundation

- FastAPI control-plane skeleton with liveness and database-readiness endpoints.
- PostgreSQL service on a private Docker network.
- Nginx reverse proxy.
- Docker Compose deployment for a single VPS.
- Non-root, read-only control-plane container.
- Loopback-only HTTP binding for the initial environment.

### PH-02 — Operator authentication baseline

- Bootstrap operator credential exchange.
- Short-lived HMAC-SHA256 signed bearer tokens.
- Protected operator identity endpoint.
- Fail-closed behavior when authentication secrets are not configured.
- Automated authentication tests.

### PH-03 — AI-native deployment API baseline

- Authenticated deployment-intent submission and status lookup.
- Tenant-scoped persistence and idempotency keys.
- Transactional deployment-intent audit events.
- Strict runtime and repository URL validation.
- Python SDK for the shared control-plane API.
- Workload execution remains disabled; requests are recorded, not built or deployed.

### PH-04 — Durable worker queue foundation

- PostgreSQL-backed deployment queue primitives with exclusive leases, lease expiry and retry recovery.
- Worker state transition contract and migration 002.
- No customer code executor is enabled.

### PH-05 — Customer identity and workspace foundation

- Customer registration and credential exchange with salted SHA512-CRYPT password hashes.
- Short-lived signed customer tokens carrying a tenant identifier.
- Initial owner membership and tenant workspace creation.
- Tenant-scoped website project records with shared/dedicated plan selection.
- Customer site endpoints enforce customer-role tokens and tenant scoping.
- Migration 003 creates customer, tenant, membership and site tables.

### PH-06 — Website release archive registry

- Tenant-scoped ZIP upload, immutable archive storage and SHA-256 integrity metadata.
- Upload validation rejects traversal paths, symlinks, encrypted archives, corrupt files and oversized archives.
- Release history and tenant-scoped release selection.
- Original ZIP files are stored in a persistent artifact volume; the API does not execute customer content.

### PH-07 — Custom domain ownership verification

- Customer can attach a custom hostname to a website project.
- Picho generates a unique TXT challenge under _picho-verification.hostname.
- Verification checks the DNS TXT record and records verified status.
- Domain ownership and site association are tenant-scoped.
- Domain verification does not itself activate routing or issue certificates.

### PH-08 — Static website publishing

- Publication requests are queued and processed by a separate non-root worker with lease fencing.
- Worker validates archive paths and file types, rejects symlinks and special files, and enforces compressed/expanded size and file-count limits.
- Static content is extracted into immutable tenant/site/release directories; customer files are never executed.
- The active published-release pointer changes transactionally only after extraction succeeds. A failed publication leaves the previous live release intact.
- Nginx routes verified custom hostnames to a separate static origin with a read-only site volume and a SELECT-only PostgreSQL identity.
- Static websites are served over HTTPS through the PH-09 Caddy edge when DNS and public ingress are configured. Dynamic application runtimes remain disabled.
### PH-10.1 — Authentication abuse protection

- Persistent PostgreSQL-backed rate limits protect operator/customer login and customer registration.
- Login limits: 20 attempts per client IP, 10 per normalized email, and 5 per IP/email pair per 15 minutes.
- Registration limit: 3 attempts per client IP per hour.
- Exceeded limits return HTTP 429 with Retry-After.
- HMAC-SHA256 key digests prevent raw email addresses and IP addresses from being stored in the counter table.
- Forwarded client-IP headers are not trusted until trusted proxy ranges are explicitly configured.
- Migration 008 adds rate-limit storage. Expired-row cleanup is an outstanding operational task.

### PH-10.3.4.1 — Support SLA policy and database foundation

**Qualification: passed** — PR validation run #318 passed all four jobs.

- Platform-default and tenant-specific SLA policies are modeled by priority, with positive response and resolution targets in business minutes.
- Per-ticket SLA records snapshot the selected priority and targets and reserve fields for deadlines, first response, resolution, pauses and breach timestamps.
- SLA audit events record policy, deadline, response, resolution and pause/resume transitions with actor attribution.
- No default target values are seeded; service commitments must be explicitly configured.

### PH-10.3.4.2 — Business-hours SLA deadline calculation

**Qualification: passed** — GitHub Actions run #333 passed all four jobs, including 100 control-plane tests and PostgreSQL business-calendar migration/integration coverage.

- Business calendars support IANA timezones, tenant scope, platform/tenant default markers and multiple daily work intervals.
- Holiday dates close the calendar for the corresponding local date.
- SLA policies can reference a business calendar.
- Deadline calculations add business minutes across working intervals, weekends, holidays and daylight-saving transitions; deadlines are returned as UTC-aware timestamps.
- Invalid timezones, naive start timestamps, overlapping/empty schedules and unsupported intervals fail explicitly.

### PH-10.3.4.3 — SLA breach monitoring and internal escalation

**Qualification: passed** — GitHub Actions run #353 passed all four jobs, including the PostgreSQL integration test for idempotent breach escalation.

- A dedicated, least-privilege SLA monitor checks active ticket SLA records every 30 seconds.
- Due first-response and resolution deadlines are marked breached transactionally with their audit events and internal notification outbox records.
- Row locking with `SKIP LOCKED`, persisted breach timestamps and unique event keys make concurrent/repeated scans idempotent.
- Escalation emails are routed only to the configured support inbox; customer recipients are not used.
- The notification worker formats response and resolution breach alerts without including conversation bodies.
- Approaching-deadline warnings and configurable escalation tiers are not included in this milestone.

### PH-10.3.4.5 — SLA lifecycle integration

**Qualification: passed — GitHub Actions run #433 passed all four jobs, including 114 control-plane tests and seven PostgreSQL ticket/SLA integration tests.** This milestone wires SLA initialization and state transitions into the ticket transaction path.

- New tickets resolve an enabled tenant-specific SLA policy by priority, falling back to the platform policy for that priority.
- Response and resolution deadlines are calculated using the policy's business calendar (or the tenant/platform default calendar) and stored with an immutable per-ticket target snapshot.
- Ticket creation, initial customer reply, notification outbox insertion and SLA initialization share one PostgreSQL transaction. If the required policy or calendar is not configured, ticket creation fails explicitly with HTTP 503 rather than silently creating an untracked ticket.
- The first public operator reply records the first-response timestamp exactly once. Private operator notes do not count.
- Moving a ticket to waiting_customer pauses its SLA. Returning it to an active status resumes it and extends outstanding deadlines only by business-calendar time elapsed during the pause; weekends, holidays and closed intervals are excluded.
- Resolving/closing a ticket completes the SLA; reopening it reactivates the SLA and calculates a fresh resolution deadline. First-response history is retained.
- Priority changes select the matching tenant/platform policy, refresh the target snapshot and recalculate outstanding deadlines.
- SLA audit events are written in the same transaction as ticket lifecycle changes and retain actor attribution.
- The operator dashboard exposes paused tickets as a distinct bucket and does not misclassify their frozen deadlines as active breaches.
- Lifecycle coverage verifies initialization, first-response idempotency, pause/resume, resolution/reopening, priority recalculation and paused-dashboard classification.

**Operational prerequisite:** configure enabled SLA policies for every ticket priority and an enabled business calendar with working intervals before accepting support tickets. No target values or business hours are invented or seeded.

### PH-10.3.4.6 — SLA warning windows and tiered escalation

**Qualification: passed — GitHub Actions run #454 passed all four jobs**, including control-plane tests, PostgreSQL migration/integration tests, Compose validation and SDK import. This milestone extends the existing SLA monitor and notification outbox.

- Per-priority, per-metric rules configure warnings a specified number of business minutes before a response or resolution deadline.
- Additional escalation levels can trigger after a breach, measured in business minutes after the deadline.
- Warning and escalation evaluation uses the ticket's snapshotted business calendar, including its timezone, working intervals and holidays.
- Events are inserted into the durable internal support outbox and the SLA audit history in the same transaction. Deterministic event keys prevent duplicate warnings and escalation levels on repeated scans.
- Escalation email messages include ticket metadata and level only, never customer conversation bodies. All warning and escalation events route to the configured support inbox.
- No warning thresholds or escalation tiers are seeded. Operators must explicitly configure enabled rows in `picho_support_sla_escalation_rules` for the required priorities and metrics. `trigger_type` is `before_deadline` or `after_breach`; `threshold_business_minutes` is measured against the ticket's business calendar and `escalation_level` identifies the tier.
- Migration 015 adds the rule table and per-ticket calendar snapshot, and backfills calendar snapshots for existing SLA tickets where a configured default exists.

### PH-10.3.5.1 — Live customer support chat

**Qualification: passed — GitHub Actions Picho workflow run #443 passed all four jobs**, including control-plane tests, console JavaScript syntax checks, PostgreSQL migration/integration coverage for migration 017 and live chat, Compose validation and SDK import. Adds a real-time, persistent customer/operator chat channel alongside the existing asynchronous support ticket centre.

- Customers can start or resume one active live conversation per tenant from the customer console. Operators get a shared queue, can accept/assign a conversation, reply in real time and close it.
- Conversation and message history is stored in PostgreSQL. A monotonically increasing message sequence supports polling/recovery without relying on a single in-memory API process.
- FastAPI WebSockets deliver new messages to both sides. The console includes connection status and reconnect actions.
- WebSocket access uses short-lived, one-time, random connection tickets issued only after the normal customer/operator bearer token has been validated. Ticket digests are stored; raw connection tickets expire after 90 seconds and can be consumed once.
- Customer conversation and message access is tenant-scoped. Operator-only queue and assignment endpoints require operator role. Chat messages are limited to 4,000 characters and rate-limited per socket.
- The Nginx control-plane proxy forwards WebSocket upgrade headers and permits long-lived connections. Public customer-domain routing is not broadened by this milestone.
- Migration 017 creates conversations, messages and single-use WebSocket ticket tables. Apply it after migration 016.
- No attachments, typing indicators, presence roster, transcript export or external messaging integrations are included yet.

### PH-10.3.4.7 — SLA escalation rule administration

**Qualification: passed** — PR #392 / GitHub Actions run #471 passed all four jobs. This milestone makes PH-10.3.4.6 configurable from the operator console rather than requiring direct PostgreSQL edits.

- Operator-only APIs list, create and update SLA warning/escalation rules. Rule priority, metric, trigger type, business-minute threshold and escalation level are validated at the API boundary.
- The Admin Console provides an SLA rules page to create, edit, enable and disable rules, and shows recent rule-change audit history.
- Rule changes and their before/after values are written atomically to a dedicated audit table with the operator identity.
- Duplicate rule definitions return HTTP 409. Rule deletion is intentionally not offered; operators can disable a rule without losing its history.
- No default thresholds or escalation levels are seeded. Existing rules remain unchanged by the migration.
- Migration 016 creates the rule-administration audit table. Apply it after migration 015 before using the new APIs or console page.

### PH-10.3.4.4 — SLA administration and monitoring dashboard

**Qualification: passed** — GitHub Actions run #397 passed all four jobs, including 105 control-plane tests and six PostgreSQL integration tests.

- Operator-only dashboard reports active, breached, approaching, on-track and completed SLA records.
- First-response and resolution compliance percentages include their measured sample counts.
- Operators can filter the SLA ticket queue and inspect response/resolution deadlines, health, priority, workspace and assignment.
- Per-ticket SLA audit history shows policy and deadline transitions, response/resolution outcomes and breach events.
- The approaching window is configurable from 1 to 1,440 wall-clock minutes; the console provides common presets.
- SLA dashboard APIs require operator authentication and exclude customer email addresses, ticket conversation bodies and notification payloads.
- Tickets without initialized SLA records are not shown. PH-10.3.4.5 now initializes SLA records for newly created tickets and synchronizes response, resolution, pause/resume, reopen and priority changes through the ticket lifecycle.

### PH-10.3.3 — Support notification operations dashboard

**Qualification: passed** — GitHub Actions run #292 passed all four jobs, including 91 control-plane tests and both PostgreSQL integration tests.

- Operator-only dashboard shows pending, processing, sent and dead notification counts plus recent delivery events.
- Status filtering and bounded pagination support operational inspection.
- The API and console expose delivery metadata only; outbox payloads and customer conversation bodies are excluded.
- Operators can requeue a dead-letter event in place. Requeue is conditional on dead status and does not create a duplicate event.
- Requeue resets the attempt counter for the new delivery cycle and clears the previous delivery error.
- API and PostgreSQL integration tests cover authorization, payload exclusion, dead-letter visibility and retry behavior.

### PH-10.3.2 — Durable support email notifications

**Qualification: passed** — GitHub Actions run #268 passed all four jobs, including the real PostgreSQL migration/integration tests, control-plane suite, Compose validation and SDK import.

- Support-ticket events write notification records to a PostgreSQL outbox in the same transaction as ticket creation or reply persistence.
- A separate least-privilege `notification-worker` Compose service sends generic email notifications for new tickets, customer replies and public operator replies.
- Private operator notes never create notifications; email bodies contain ticket metadata and a console link, not conversation text.
- Outbox claims use row locks and `SKIP LOCKED`; expired leases can be reclaimed after worker failure.
- SMTP failures are retried with exponential backoff and eventually moved to a dead state for operator inspection.
- Migration 011 creates the durable outbox. Configure `PICHO_SUPPORT_EMAIL` and the existing SMTP settings before starting the worker.

### PH-10.3.1 — Customer support ticketing

- Customer ticket creation, tenant-scoped ticket lists and ticket conversation history.
- Customer-selected category and low/normal/high priority.
- Operator-wide ticket queue with status filters, assignment, priority and status management.
- Operator replies and private internal notes; internal notes are never returned by customer endpoints.
- Replies are stored as durable PostgreSQL records and update ticket activity/status.
- Ticket access is enforced by customer/operator roles and tenant scope.
- Migration 010 creates ticket and reply tables with status/category/priority constraints and indexes.

### PH-10.2 — Customer email verification

- New customer registrations create pending accounts and do not issue customer sessions.
- A cryptographically random, single-use verification token is emailed; only its SHA-256 digest is stored.
- Verification links expire after 24 hours. The token stays in the URL fragment, is not sent in HTTP requests, and is consumed only when the user submits the confirmation form.
- Customer login is blocked until the email is verified. Legacy customer tokens without the verified-email claim are rejected after this upgrade.
- Verification resend uses separate per-IP and per-email hourly limits and returns a generic response to avoid disclosing whether an address is registered.
- SMTP delivery is configured through environment variables. Registration fails closed if email delivery is not configured or fails; the pending account can request a resend.
- Migration 009 adds the verification state and token table.

### PH-09 — Secure public hosting

- Caddy is the HTTPS edge in front of the existing Nginx router.
- On-Demand TLS is restricted by a private authorization check: only verified custom domains with an active published release may obtain certificates.
- Caddy persists certificates and renews them automatically; customer-domain HTTP is redirected to HTTPS.
- Only Caddy publishes public ports 80/443 (TCP and optional HTTP/3 UDP). Nginx exposes the operator control plane separately on host loopback 127.0.0.1:8080; its public port-80 default host returns 404.
- The edge binds to loopback by default. Public ingress requires an explicit operator setting plus DNS and firewall configuration.
- Cloudflare DNS automation and Cloudflare Tunnel are not enabled yet.


PH-05 through PH-10.3.4.3 are MVP foundations, not a public production launch. Authentication throttling is implemented, but customer email verification is implemented but requires a configured, tested SMTP relay before registration is enabled publicly. MFA, password recovery, account suspension and token revocation, multi-user invitations, billing, Cloudflare integration, mailbox hosting, dynamic workload execution, rate-limit retention cleanup, resource quotas, abuse controls, monitoring and production backup/restore remain future milestones. Do not expose unrestricted public registration until these controls are implemented.

## PH-MAIL-02 — Mailbox management foundation

**Implementation status: control-plane API/database foundation implemented; external mail-server provisioning remains unqualified.**

- Migration 018 adds tenant-scoped mail domains, mailbox credential records, quotas, aliases and audit events.
- Customer APIs support registering/listing mail domains, creating/listing mailboxes, changing mailbox passwords, changing quotas, suspending/reactivating and soft-deleting mailboxes, and creating/listing aliases.
- Mailbox passwords are stored only as salted SHA512-CRYPT hashes; plaintext passwords are never returned by APIs.
- Mailbox/domain operations enforce tenant scope in SQL and customer/operator role boundaries at the API.
- Operator APIs expose aggregate mailbox counts and lifecycle audit metadata.
- Mailbox creation is gated on verified domain ownership and DNS readiness. External mail-server provisioning is handled by the later adapter milestone.
- This milestone stores control-plane records only. It does not create Postfix/Dovecot users, provision Maildir storage, accept SMTP, or provide IMAP/webmail.

Apply migration 018 after migration 017 before using these APIs.



## PH-MAIL-03 — Provisioning outbox and isolated adapter worker

**Implementation status: control-plane adapter integration implemented; external mail server adapter remains to be deployed.**

- Migration 019 adds a durable tenant-scoped provisioning outbox with leases, idempotency keys, bounded retries and dead-letter state.
- Mailbox and alias lifecycle changes enqueue provisioning jobs transactionally.
- An opt-in worker sends signed HTTPS requests to a separately operated adapter. It does not mount the Docker socket or execute shell commands.
- Adapter requests include bearer authentication, timestamped HMAC-SHA256 signatures and stable idempotency keys.
- Mailbox create/suspend/reactivate/delete states advance only after successful adapter acknowledgement.
- Operator APIs expose provisioning queue counts and safe job metadata.
- The worker stays idle until both `PICHO_MAIL_PROVISIONER_URL` and `PICHO_MAIL_PROVISIONER_TOKEN` are configured.
- Start the opt-in worker with `docker compose --profile mail up -d --build mail-provisioner-worker`.

See [PH-MAIL-03 provisioning contract](docs/PH-MAIL-03-provisioning-contract.md). This milestone does not itself deploy Postfix/Dovecot or enable SMTP/IMAP delivery.

## PH-MAIL-04 — Mail-domain DNS verification

**Implementation status: ownership challenge and DNS readiness API added.**

- Migration 020 stores a single-use domain verification challenge and DNS readiness snapshot.
- Customers can request a TXT ownership challenge and verify it through public DNS.
- Mail DNS checks report MX, SPF, DKIM and DMARC observations separately.
- The expected MX hostname is configured with `PICHO_MAIL_HOSTNAME`; the DKIM selector defaults to `picho` and can be changed with `PICHO_MAIL_DKIM_SELECTOR`.
- DNS readiness is reported as incomplete until all required records are observed. Domain ownership verification is a separate gate used before mailbox creation.
- Customers can generate a 2048-bit DKIM keypair; the private key is encrypted at rest with AES-256-GCM and only the public TXT value is shown to the customer.
- DKIM provisioning is queued to the isolated adapter; the worker decrypts the private key only in memory and sends it over the authenticated TLS channel.
- The customer console exposes DNS setup, verification, DKIM publication instructions and readiness checks.

DKIM private-key encryption requires a dedicated 32-byte `PICHO_MAIL_DKIM_ENCRYPTION_KEY`. The external adapter must install and protect the key on the mail host. Live DNS changes are not performed automatically.

## PH-MAIL-05 — Customer Mail console

**Implementation status: customer console foundation implemented.**

- A Mail section is available in the customer workspace.
- Customers can add domains, request and verify ownership TXT challenges, generate DKIM keys, and inspect MX/SPF/DKIM/DMARC readiness.
- Customers can create mailboxes only after domain ownership and required DNS readiness pass, then view mailbox status and quota, change passwords and quotas, suspend/reactivate and request deletion.
- Customers can create aliases and view configured IMAP/SMTP client settings.
- Webmail launch is shown only when the mail service is explicitly enabled and a webmail URL is configured.
- The console clearly distinguishes queued/provisioning mailboxes from active ones; it does not imply SMTP/IMAP is live.

## PH-MAIL-06 — Operator Mail operations

**Qualification: passed — GitHub Actions run #1061 passed all four jobs**, including control-plane tests, SDK import, Compose/Postfix image validation, migration validation and Chromium browser acceptance.

- Operator console shows mail domains, DNS/DKIM state, mailbox inventory, provisioning queue counts and audit history.
- Operators can suspend/reactivate mailboxes and suspend/reactivate domains. Domain suspension queues mailbox suspension for the domain's mailboxes.
- Dead provisioning jobs can be retried by an operator; retry actions are audited.
- Operator-only abuse complaint intake supports domain/mailbox targets, validated complaint categories and source types, provider-reference deduplication, and the lifecycle new → investigating → actioned/dismissed. Resolution notes are required for terminal dispositions.
- Operator-only mail operations alerts expose queue backlog, dead-job and expired-lease conditions with durable alert records, acknowledgement, resolution/reopen synchronization and notification retry/recovery.
- Provisioning queue, complaint and alert views exclude password hashes, DKIM private keys and message contents. Customer-role access to operator complaint endpoints is rejected.
- Postfix authenticated-submission guardrails configure per-client connection, message and recipient rate limits. These are configuration safeguards; they do not constitute live abuse monitoring or production mail acceptance.
- Migration 023 adds mail operator audit actions; migration 024 adds abuse complaint and operations alert storage.
- The browser acceptance test exercises complaint creation and lifecycle transitions, plus alert acknowledgement, resolution/reopen and notification retry.

**Safety boundary:** PICHO_MAIL_SERVICE_ENABLED remains false; the Compose mail profile remains opt-in and public SMTP/IMAP ingress remains closed. PH-MAIL-06 qualifies operator/control-plane functionality only. It does not qualify an externally reachable mail service or production delivery.

## PH-MAIL-07 — Webmail integration

**Implementation status: Roundcube deployment and routing integration implemented; isolated runtime and security acceptance remain pending.**

- Official Roundcube 1.7.7 Apache image is available only through the opt-in Compose `mail` profile. Its SQLite state is persisted separately from the Picho control-plane database.
- Roundcube connects only to internal Dovecot IMAPS and Postfix authenticated submission. Customers cannot choose an arbitrary IMAP host.
- IMAP and SMTP TLS peer verification uses the configured mail hostname for certificate identity/SNI. Roundcube uses each mailbox's own credentials for both protocols.
- Caddy routes the exact configured webmail hostname over a private Docker network. On-demand certificate authorization permits that hostname only when mail is enabled and the HTTPS URL matches exactly.
- Roundcube has no host-published ports, uses a read-only config mount and root filesystem, and receives no Picho PostgreSQL credentials, adapter access or mailbox storage.
- The customer API publishes a webmail URL only when HTTPS, hostname and URL match. HTTP, mismatched hosts, embedded credentials, paths, query strings and fragments are rejected.
- Configure `PICHO_WEBMAIL_HOSTNAME`, matching `PICHO_WEBMAIL_URL`, `PICHO_ROUNDCUBE_DES_KEY` (24 random characters), and valid mail TLS. Start the complete opt-in mail stack only on an isolated qualification host with `docker compose --profile mail up -d`.
- The mail profile remains disabled by default. This does not qualify login, send/receive, attachment handling, session security, backups or production delivery. Complete PH-MAIL-08 before enabling customer mail.

See [PH-MAIL-07 webmail integration](docs/PH-MAIL-07-webmail-integration.md) for configuration and acceptance steps.

## PH-MAIL-08 — Production acceptance

**Status: pending dedicated mail infrastructure and live acceptance.**

Required before launch: dedicated mail host/cluster, inbound/outbound SMTP policy confirmation, stable IP and PTR control, firewall/TLS setup, actual Postfix/Dovecot/Rspamd configuration, DNS and DKIM verification, real inbound/outbound delivery and spam testing, queue/abuse monitoring, mailbox backup and restore drills, security review and customer/operator end-to-end acceptance. See the [PH-MAIL-08 production acceptance runbook](docs/PH-MAIL-08-production-acceptance.md) for the release checklist and evidence requirements.

## Quick start

Requirements:

- Ubuntu Server 24.04 LTS (recommended VPS baseline).
- Docker Engine and the Docker Compose plugin.
- A non-root operator account with permission to run Docker.

From the repository root:

```bash
cd products/picho/deploy
cp .env.example .env
```

Edit `.env` and set strong unique values for every placeholder. Generate the authentication signing secret with:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Start the environment:

```bash
docker compose up -d --build
docker compose ps
```

Verify the local endpoints:

```bash
curl --fail http://127.0.0.1:8080/health/live
curl --fail http://127.0.0.1:8080/health/ready
```

Stop the environment:

```bash
docker compose down
```

Persistent PostgreSQL data is kept in the named `picho_pgdata` volume. `docker compose down -v` deletes that volume and must not be used where data needs to be retained.

## Database migrations

Before using deployment endpoints, apply the SQL migration through the controlled operator migration process:

```bash
for migration in ../control-plane/migrations/001_deployments.sql ../control-plane/migrations/002_provisioner_leases.sql ../control-plane/migrations/003_customer_tenants_sites.sql ../control-plane/migrations/004_site_releases.sql ../control-plane/migrations/005_custom_domains.sql ../control-plane/migrations/006_static_publication.sql ../control-plane/migrations/007_origin_readonly_role.sql ../control-plane/migrations/008_auth_rate_limits.sql ../control-plane/migrations/009_customer_email_verification.sql ../control-plane/migrations/010_support_tickets.sql ../control-plane/migrations/011_support_notification_outbox.sql ../control-plane/migrations/012_support_sla_foundation.sql ../control-plane/migrations/013_support_business_calendars.sql ../control-plane/migrations/014_support_sla_escalations.sql ../control-plane/migrations/015_support_sla_warning_escalation.sql ../control-plane/migrations/016_support_sla_rule_administration.sql ../control-plane/migrations/017_support_live_chat.sql ../control-plane/migrations/018_mailbox_management.sql ../control-plane/migrations/019_mail_provisioning_outbox.sql ../control-plane/migrations/020_mail_dns_readiness.sql ../control-plane/migrations/021_mail_dkim_keys.sql ../control-plane/migrations/022_mail_auth_readonly_role.sql ../control-plane/migrations/023_mail_operator_audit_actions.sql ../control-plane/migrations/024_mail_abuse_and_operations_alerts.sql ../control-plane/migrations/025_domain_recovery_audit.sql; do
  case "$migration" in
    */007_origin_readonly_role.sql)
      docker compose exec -T db sh -c 'exec psql -v origin_password="$PICHO_ORIGIN_DB_PASSWORD" -v ON_ERROR_STOP=1 -U picho -d picho' < "$migration"
      ;;
    */022_mail_auth_readonly_role.sql)
      docker compose exec -T db sh -c 'exec psql -v mail_auth_password="$PICHO_MAIL_AUTH_DB_PASSWORD" -v ON_ERROR_STOP=1 -U picho -d picho' < "$migration"
      ;;
    *)
      docker compose exec -T db psql -v ON_ERROR_STOP=1 -U picho -d picho < "$migration"
      ;;
  esac
done
```

Run the command from `products/picho/deploy`. These migrations create deployment intent, worker lease, customer identity, tenant, membership, website project, release registry, custom domain and publication job tables, plus a read-only database identity for the static origin, persistent authentication rate-limit counters, customer email-verification state/tokens, and customer support ticket/conversation records, durable support notification outbox records, and support SLA policies, per-ticket state and audit history, plus timezone-aware support business calendars, weekly working intervals and holiday dates, and configurable SLA warning/escalation rules with per-ticket calendar snapshots, plus tenant-scoped live chat conversations, persistent messages and single-use WebSocket connection tickets, read-only mail authentication access, operator mail audit actions, abuse complaint records and durable mail operations alerts, plus custom-domain recovery and deletion audit events. The API does not run schema migrations automatically.

## Deployment boundary

The Caddy edge binds to `127.0.0.1` by default. Set `PICHO_PUBLIC_HTTP_BIND=0.0.0.0` only after DNS, firewall and TLS preflight. The public Nginx default host returns 404; the control plane is available only through host loopback at 127.0.0.1:8080. Do not expose the control-plane API or database directly to the public internet. Verified customer domains with an active published release can obtain certificates through the private Caddy authorization check. Cloudflare Tunnel and DNS automation remain planned.

Never mount `/var/run/docker.sock` into the control-plane API. Future workload provisioning must be performed by a separately isolated, narrowly permissioned worker with explicit authorization and resource limits.

The deployment API accepts repository metadata and a constrained runtime selection only. It does not accept shell commands, Docker arguments, secret values or arbitrary environment injection. A queued deployment means the intent was recorded; it does not mean a dynamic application build started. Static website ZIP releases can be published by the isolated static publisher after a customer requests publication.

## Hosting modes

The product architecture supports two future service modes:

- **Shared:** customer sites run in separately identified and resource-limited workloads on shared host capacity. Shared does not mean sharing a writable filesystem or process namespace.
- **Dedicated:** a customer receives a separately allocated workload boundary and dedicated resource allocation. The exact isolation level (container, VM, or dedicated VPS) will be stated in the plan and enforced by the provisioner.

Neither dynamic customer workload mode is enabled by the current implementation. Shared/dedicated labels are recorded as plan metadata only; no application runtime is provisioned. Static HTML, CSS, JavaScript and assets can be served from verified custom domains.


## Repository recovery and legacy architecture

The consolidated standalone repository and the preserved v0.4 implementation are documented in [Repository Recovery and Reconciliation](docs/REPOSITORY-RECOVERY.md). The active codebase uses the modular control plane, customer/operator console, and the PH-01 through PH-MAIL migration sequence; older standalone implementation files are retained under `legacy/standalone-v0.4/` for reference.
