# Picho Mail — PH-MAIL-01 Architecture and Deployment Foundation

## Status

Design baseline for the Picho Mail product. This document does not claim that mail hosting is deployed or production-ready.

Picho Mail extends the existing Picho Hosting customer and operator consoles. It does not introduce a second customer identity system or a duplicate control panel.

## Product boundary

Picho Mail provides hosted email for customer-owned domains:

- Mailbox creation, suspension, deletion and quota management.
- Domain-level mail routing and DNS readiness checks.
- SMTP receiving and authenticated submission.
- IMAP mailbox access.
- Webmail.
- Aliases and forwarding, subject to abuse controls.
- Operator visibility into queues, storage, delivery health and abuse signals.

The existing Picho SMTP notification integration remains for platform-generated verification and support messages. Customer mailbox traffic must be isolated from platform notification traffic by credentials, policy and operational boundaries.

## Proposed service architecture

| Service | Responsibility |
|---|---|
| Postfix | Internet-facing SMTP receive and authenticated message submission |
| Dovecot | IMAP access, mailbox authentication and local delivery integration |
| Rspamd | Spam filtering, policy and DKIM signing |
| ClamAV | Optional malware scanning integration, enabled only after capacity testing |
| Maildir storage | Persistent per-domain/per-mailbox message storage |
| Roundcube | Browser-based webmail |
| Picho Mail API/worker | Tenant-scoped mailbox lifecycle and reconciliation |
| Picho control plane | Existing customer/operator UI and authorization boundary |

Postfix and Dovecot are established protocol components. Picho will own the provisioning, tenant policy, lifecycle, monitoring and customer experience rather than implement SMTP or IMAP from scratch.

## Integration with the existing control panel

Add a Mail section to the existing customer console:

- Mail domains and DNS setup.
- Mailboxes and aliases.
- Quota and usage.
- Password reset.
- Mail client settings.
- Webmail launch.

Add operator pages to the existing admin console:

- Mail domains and mailbox inventory.
- Mail server health and queue depth.
- Storage consumption and quota exceptions.
- Delivery failures and abuse/suspension actions.
- Domain DNS and reverse-DNS readiness.

All mailbox and domain records must be tenant-scoped. Customer API operations must enforce tenant ownership in the database query, not merely filter results in the UI.

## Data and security requirements

- Store password hashes using a modern password-hashing scheme; never store mailbox plaintext passwords.
- Keep mail data on dedicated persistent volumes, separate from web release and artifact volumes.
- Encrypt network traffic with TLS for SMTP submission, IMAP and webmail.
- Restrict SMTP relay: authenticated users may submit only under explicit sender/recipient policy; unauthenticated clients must never relay arbitrary mail.
- Apply per-mailbox and per-domain quotas, message-size limits, connection limits and rate limits.
- Provide mailbox suspension and domain suspension controls for abuse response.
- Keep customer message bodies out of application logs and support notification emails.
- Maintain auditable lifecycle events for mailbox creation, credential changes, suspension and deletion.
- Protect backups and test mailbox restore, not just database restore.
- Do not expose mail administration APIs or storage to the public internet.

## DNS and deliverability requirements

For each customer domain, guide and validate:

- MX records.
- SPF policy.
- DKIM public key.
- DMARC policy.
- A/AAAA records for mail hostnames.
- PTR/reverse DNS for the sending IP.
- TLS certificates and MTA-STS/TLS reporting as a later hardening step.

A domain must not be marked mail-ready solely because an MX record exists. The control plane should distinguish configured, verified, degraded and blocked states.

## Infrastructure gate

Do not place production customer mailboxes on the existing small Oracle Always Free web-hosting VM without a separate capacity and provider-policy review.

Before public mail service, provision a dedicated mail host or mail cluster with:

- Stable public IP and provider permission for inbound/outbound SMTP.
- Confirmed outbound TCP/25 availability.
- Configurable PTR/reverse DNS.
- Persistent, monitored storage sized for mailbox retention and backups.
- Firewall rules for SMTP 25, submission 587 (and optionally 465), IMAPS 993, and HTTPS webmail.
- Hostname and DNS under Picho operational control.
- Monitoring, queue alerting, backup and tested restore.

If outbound TCP/25 or PTR control is unavailable, the platform cannot claim independent direct-to-internet mail delivery from that host. A separately selected smarthost would then be required for outbound delivery.

## Delivery sequence

1. PH-MAIL-01: Architecture and infrastructure preflight.
2. PH-MAIL-02: Mail domain and mailbox data model, migrations and tenant-scoped API.
3. PH-MAIL-03: Mail server deployment, authentication and provisioning adapter.
4. PH-MAIL-04: DNS readiness and DKIM automation.
5. PH-MAIL-05: Customer Mail console integration.
6. PH-MAIL-06: Operator mail operations and abuse controls.
7. PH-MAIL-07: Webmail integration.
8. PH-MAIL-08: End-to-end acceptance, deliverability, backup/restore and security qualification.

## Acceptance criteria for PH-MAIL-01

- Architecture and service boundaries are documented.
- Existing Picho control plane and SMTP notification path remain unchanged.
- Production infrastructure prerequisites are explicit.
- No mail service is exposed publicly or declared production-ready by this design milestone.
