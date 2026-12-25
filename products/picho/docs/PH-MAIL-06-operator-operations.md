# PH-MAIL-06 — Operator mail operations and abuse controls

## Status

**Control-plane operator workflow and initial abuse/operations guardrails implemented; CI and production-host qualification are the remaining gates.** This milestone does not qualify SMTP delivery, public ingress, abuse detection efficacy or production mail operations.

## Operator capabilities

The existing operator Mail Operations page and API provide:

- Fleet overview counts for domains, mailboxes, suspended mailboxes, pending/processing provisioning jobs and dead-letter jobs.
- Tenant-aware domain and mailbox inventory.
- Domain suspension and reactivation. Suspending a domain queues suspension for its active mailboxes; reactivation requires verified DNS and queues mailbox reactivation.
- Individual mailbox suspension and reactivation.
- Provisioning queue inspection with bounded result limits and sanitized error codes.
- Explicit retry of dead-letter provisioning jobs, with attempts and lease state reset.
- Abuse complaint intake for provider feedback-loop reports, customer reports and external-provider/operator reports. Records contain a target, category, provider reference and sanitized summary; message bodies and credentials are not accepted.
- Complaint triage through new, investigating, actioned and dismissed states. Closing a complaint requires an operator resolution note. Operators can use the existing domain/mailbox suspension controls after reviewing a report.
- Operations alert inventory, acknowledgement and retry of failed alert-email delivery.

All operator routes require the operator role. Customer-facing routes remain tenant-scoped and do not expose the global operator inventory.

## Submission abuse guardrails

The Postfix authenticated submission service applies initial anvil limits:

- 20 new client connections per 60-second rate window.
- 10 concurrent client connections.
- 60 messages per client per rate window.
- 100 recipients per client per rate window.

These are **per source IP**, not per authenticated mailbox. They provide a conservative first-line guardrail, but may group multiple users behind NAT and do not replace per-account quotas or provider feedback-loop automation. The limits must be tuned against real traffic before public launch. Unauthenticated relay remains denied and submission still requires TLS and Dovecot authentication.

## Provisioning queue monitoring and alert delivery

The mail operations worker runs only under the opt-in Compose `mail` profile. It monitors the durable provisioning outbox for:

- Dead-letter jobs (critical).
- A pending backlog at or above `PICHO_MAIL_ALERT_PENDING_THRESHOLD` (default 50), or an oldest ready job at least `PICHO_MAIL_ALERT_OLDEST_PENDING_SECONDS` old (default 300 seconds).
- Processing jobs whose worker lease has expired (critical).

Alert state is durable and deduplicated by condition. A condition is resolved automatically after the queue returns below its threshold. If it recurs later, the existing alert reopens and a new notification is queued. The worker sends metadata-only notifications to `PICHO_SUPPORT_EMAIL` using the configured platform SMTP relay. SMTP failures use bounded exponential retry; after eight failures the notification is marked dead and an operator can retry it from the console. If SMTP is not configured, notifications remain pending and are not burned through retry attempts.

This worker monitors the **Picho Mail provisioning queue**, not the Postfix SMTP delivery queue. Postfix queue-depth, deferred-message and disk-pressure monitoring remain part of PH-MAIL-08 host/cluster qualification; no claim is made that this worker observes the MTA queue.

## Database consistency and audit

Migration 023 adds the operator domain suspension/reactivation and provisioning retry audit actions that were missing from migration 018's allow-list. Migration 024 adds the complaint and alert tables and extends the audit allow-list. Complaint target foreign keys enforce tenant consistency. Provider feedback references are unique when supplied.

## Verification

- Apply migrations 001–024 to a clean PostgreSQL database.
- Exercise domain suspension/reactivation and dead-letter retry.
- Exercise complaint creation, listing, triage and duplicate provider-reference rejection.
- Exercise alert creation, acknowledgement, automatic resolution and reopening.
- Verify queue thresholds and that alert emails contain no message bodies or credentials.
- Verify authenticated submission limits and existing anti-open-relay/TLS/milter settings.
- Confirm all operator APIs reject customer identities.
- CI must pass before PH-MAIL-06 is marked complete.

## Release boundary

Keep `PICHO_MAIL_SERVICE_ENABLED=false`, the Compose `mail` profile disabled and public SMTP/IMAP ports closed. PH-MAIL-08 remains the production qualification gate and requires live isolated-host tests, Postfix queue and disk monitoring, abuse/complaint operational procedures, external deliverability validation and backup/restore evidence.
