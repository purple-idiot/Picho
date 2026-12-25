# PH-MAIL-04 — DNS readiness and DKIM automation

## Status

**Control-plane implementation added; CI and runtime verification pending.** This milestone provides tenant-scoped DNS publication guidance, domain ownership verification, DNS record checks and encrypted DKIM key generation/provisioning. It does not activate public mail service or qualify deliverability.

## Customer workflow

1. Register a customer-owned domain.
2. Request a 24-hour ownership challenge:
   `POST /api/v1/customer/mail/domains/{domain_id}/dns/challenge`.
3. Publish the returned TXT record at `_picho-mail-verification.<domain>`.
4. Verify ownership:
   `POST /api/v1/customer/mail/domains/{domain_id}/dns/verify`.
5. Generate a DKIM key:
   `POST /api/v1/customer/mail/domains/{domain_id}/dkim`.
   The endpoint returns only the selector and public TXT value. The private key is encrypted before it is persisted and a durable adapter job is queued.
6. Retrieve the current DNS publication checklist:
   `GET /api/v1/customer/mail/domains/{domain_id}/dns/records`.
7. Publish the MX, SPF, DKIM and DMARC records with the customer's DNS provider.
8. Check live DNS:
   `GET /api/v1/customer/mail/domains/{domain_id}/dns/status`.

All customer routes require a customer identity and include tenant ownership in the database query. Unknown or cross-tenant domain IDs return not found. DNS record responses never include DKIM private-key material.

## DNS record behavior

- Ownership: TXT challenge at `_picho-mail-verification.<domain>`, with a 24-hour expiry.
- MX: priority 10 to the configured `PICHO_MAIL_HOSTNAME`. If the canonical mail hostname is not configured, the records response explains that MX cannot be generated.
- SPF: one apex TXT policy from `PICHO_MAIL_SPF_RECORD`. The example default `v=spf1 mx -all` is suitable only when the MX host is also the authorized outbound sender. Operators must override it to include every legitimate sender/relay before enabling strict enforcement.
- DKIM: `<selector>._domainkey.<domain>`, using the public key generated for that domain.
- DMARC: `_dmarc.<domain>`, using `PICHO_MAIL_DMARC_RECORD`. The example starts at `p=none`; tighten only after reviewing reports and alignment.

The DNS status check requires the expected MX target, exactly one syntactically complete SPF record, a DKIM record matching the generated public key, and exactly one DMARC record with a valid policy. It records a tenant-scoped readiness snapshot. DNS readiness is not proof of SMTP reachability or inbox placement.

## DKIM key custody

- RSA 2048-bit private keys are generated per domain.
- Private key PEM is encrypted with AES-256-GCM before database persistence, using the domain name as authenticated additional data.
- `PICHO_MAIL_DKIM_ENCRYPTION_KEY` must decode from URL-safe Base64 to exactly 32 bytes. Back it up securely outside PostgreSQL; losing it makes stored private keys unrecoverable.
- The provisioning worker decrypts the key in memory and sends it only to the authenticated private HTTPS adapter. The adapter installs the key with restrictive file permissions.
- The customer API returns the public TXT record only. It never returns or logs private key material.
- Key rotation is not exposed in this milestone. Do not overwrite an active selector/key without a separately planned rotation and DNS overlap procedure.

## Configuration

Set these deployment values before requesting DNS publication:

- `PICHO_MAIL_HOSTNAME`: canonical mail exchanger hostname.
- `PICHO_MAIL_DKIM_SELECTOR`: selector label, default `picho`.
- `PICHO_MAIL_DKIM_ENCRYPTION_KEY`: URL-safe Base64 encoding of a random 32-byte key.
- `PICHO_MAIL_SPF_RECORD`: complete single SPF policy for the actual outbound sending infrastructure.
- `PICHO_MAIL_DMARC_RECORD`: DMARC policy, initially `p=none` recommended.

Do not commit production secrets. The sample values in `.env.example` are configuration examples, not evidence that the mail host or sending IP exists.

## Verification and remaining release gates

Automated tests cover SPF/DMARC policy validation, DKIM TXT matching, selector validation, URL-safe encryption-key decoding, tenant isolation, authentication boundaries and DNS record publication output. The existing CI workflow applies migrations 020 and 021 and runs the control-plane suite.

Still required before production mail activation:

- Green CI for this commit and browser review of the customer DNS workflow.
- Isolated runtime test of DNS challenge expiry and resolver behavior.
- Real DNS verification using an operator-controlled mail hostname and test domain.
- Stable public mail IP, A/AAAA and PTR alignment, provider permission for inbound/outbound TCP/25.
- Runtime Rspamd DKIM signing using the provisioned private key, plus SPF/DMARC alignment tests at external receivers. The Rspamd integration code is implemented in PH-MAIL-05; runtime qualification remains outstanding.
- Monitoring, abuse controls, backup/restore and full PH-MAIL-08 production acceptance.

Keep `PICHO_MAIL_SERVICE_ENABLED=false`, the Compose mail profile disabled and public mail ports closed until the PH-MAIL-08 release gate is approved.
