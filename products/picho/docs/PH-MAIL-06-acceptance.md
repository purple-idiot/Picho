# PH-MAIL-06 — Operator Mail Operations and Abuse Controls: Acceptance Evidence

**Status: Qualified — 2026-12-26**

PH-MAIL-06 qualifies the Picho control-plane and operator workflows for mail operations. It does not qualify an externally reachable mail service or production message delivery. PH-MAIL-07 and PH-MAIL-08 remain separate gates.

## Acceptance scope

| Requirement | Evidence |
|---|---|
| Operator mail inventory | Operator console exposes mail domains, DNS/DKIM state, mailbox inventory, provisioning queue and audit history. |
| Domain and mailbox lifecycle | Operator APIs support domain/mailbox suspension and reactivation; domain suspension queues suspension for its mailboxes. |
| Dead-letter recovery | Operators can retry dead provisioning jobs; retry actions are audited. |
| Abuse complaint intake | Operator-only complaint API accepts domain/mailbox targets, validated source/category, optional provider reference and sanitized summary. |
| Complaint deduplication and triage | Provider references are unique; lifecycle is new → investigating → actioned/dismissed; terminal dispositions require a resolution note. |
| Queue monitoring | Worker computes pending backlog, oldest pending age, dead jobs and expired processing leases. |
| Durable operations alerts | Alerts are persisted, acknowledged, resolved when conditions clear, reopened when they recur, and support notification retry/recovery. |
| Data minimization and access control | Operator routes reject customer-role access. Operator views omit mailbox password hashes, DKIM private keys and message contents. |
| Submission abuse guardrails | Postfix authenticated submission has per-client connection-rate, concurrent-connection, message-rate and recipient-rate limits. |
| Schema | Migration 023 adds operator mail audit actions; migration 024 adds abuse complaint and operations alert storage. |

## CI and runtime-test evidence

Latest relevant branch validation is [Picho Hosting workflow run #504](https://github.com/purple-idiot/Picho/actions/runs/51888245944), triggered for commit `2d90d582248ec478287eb552961674ca684d5f88`.

All five jobs completed successfully:

1. `control-plane-tests`
2. `provisioner-migration-validation`
3. `compose-validation`
4. `sdk-import`
5. `Build and publish immutable container images`

The control-plane unit job ran **295 tests**, with **25 skipped** because they require the dedicated PostgreSQL integration environment. The PostgreSQL integration job explicitly ran and passed all three mail database tests:

- `test_domain_mailbox_alias_lifecycle_and_tenant_isolation`
- `test_operator_complaint_triage_and_operations_alert_lifecycle`
- `test_operator_domain_lifecycle_and_dead_job_retry_are_audited`

The same integration job completed Chromium browser acceptance. It exercised complaint creation, investigation, action with a required resolution note, alert acknowledgement, alert resolution/reopen and notification retry. Compose validation built/checked the isolated Postfix, mail adapter and Dovecot images, validated Rspamd, and validated the Compose configuration.

## Production boundary

The following are deliberately **not** claimed as PH-MAIL-06 acceptance:

- Live Postfix/Dovecot/Rspamd runtime on the production hosting VM.
- External SMTP delivery or mailbox IMAP login.
- Public SMTP/IMAP ingress, PTR/rDNS, deliverability or DNS readiness.
- Live production abuse detection or mail-service monitoring.

The mail profile remains opt-in and `PICHO_MAIL_SERVICE_ENABLED` remains false. The mail-operations worker is part of the opt-in mail profile; this acceptance proves its code and database/operator workflows in CI, not that it is running in production. Do not start the mail profile or enable customer mail as part of PH-MAIL-06.

Those runtime, webmail and production-delivery gates remain with PH-MAIL-07 and PH-MAIL-08. No production database, persistent volume, customer mailbox or live mail setting was changed for this acceptance.
