# PH-DOMAIN — Customer Domain & DNS Management

**Programme:** PH-DOMAIN  
**Repository:** `purple-idiot/Picho`  
**Branch:** `feature/picho-hosting`  
**Baseline commit:** `156e2e15a0cbf4049f0dc6e3107242506175d560`  
**Programme status:** IN PROGRESS  
**Current milestone:** PH-DOMAIN-12 — Security, integration testing and independent acceptance  
**Next action:** Complete the approved PH-DOMAIN-12 security, integration, failure/retry, concurrency, audit, secret-handling and backup/rollback acceptance checks.

## Scope lock

This roadmap is the approved scope. Execute the twelve milestones in order. Do not add milestones, enhancements, features, or scope changes midway. Any proposed change requires the user's explicit approval before work changes.

Preserve `main`; work only on `feature/picho-hosting`. Never delete, reset, overwrite, or otherwise destructively alter real customer data. Before any operation affecting customer records, databases, persistent volumes, backups, or account state, verify the target and take a backup. Prefer read-only diagnostics and non-destructive, reversible changes.

## Product rules

- **NS onboarding:** Picho creates a dedicated Cloudflare zone for the domain, provisions default DNS records, provides the assigned nameservers, and monitors delegation/activation. Cloudflare is the DNS and security provider for this mode.
- **TXT onboarding:** Picho generates and verifies its ownership TXT challenge only. The customer retains their DNS provider and responsibility for DNS, DNS security, propagation and record management. No Cloudflare zone creation, no Cloudflare DNS API changes, and no Brevo registration by Picho in this mode.
- Website DNS and mail DNS are separate concerns. Brevo integration applies only to mail-enabled NS-managed domains.
- Customer DNS edits and deletions are customer-authorised operations. Picho executes the requested operation and records it; Picho does not silently change customer records.
- Restore defaults is an explicit customer action. It restores Picho defaults without deleting unrelated/customer-created records or silently weakening existing mail policies.
- Use separate Cloudflare and Brevo API credentials. Never log credentials.
- Existing customer domains and DNS records are not automatically migrated or mutated.

## Milestones and status

Statuses: NOT STARTED, IN PROGRESS, BLOCKED, ACCEPTANCE, COMPLETE.

| ID | Milestone | Status |
|---|---|---|
| PH-DOMAIN-01 | Domain onboarding architecture | COMPLETE |
| PH-DOMAIN-02 | Cloudflare zone provisioning | COMPLETE |
| PH-DOMAIN-03 | Default DNS record engine | COMPLETE |
| PH-DOMAIN-04 | Nameserver delegation and activation | COMPLETE |
| PH-DOMAIN-05 | Customer DNS record manager | COMPLETE |
| PH-DOMAIN-06 | Default DNS restoration and recovery | COMPLETE |
| PH-DOMAIN-07 | External DNS / TXT verification | COMPLETE — ACCEPTED |
| PH-DOMAIN-08 | DNS diagnostics and health monitoring | COMPLETE — ACCEPTED |
| PH-DOMAIN-09 | Brevo sender-domain onboarding | COMPLETE — ACCEPTED |
| PH-DOMAIN-10 | Standard DMARC policy | COMPLETE — ACCEPTED |
| PH-DOMAIN-11 | Customer console and operator console | COMPLETE — ACCEPTED |
| PH-DOMAIN-12 | Security, integration testing and independent acceptance | IN PROGRESS |

## Milestone definitions and acceptance criteria

### PH-DOMAIN-01 — Domain onboarding architecture
- Separate website domains from mail-domain registrations.
- Add domain connection type: Cloudflare NS or external DNS TXT.
- Design domain lifecycle states and transitions.
- Establish tenant ownership and domain uniqueness.
- Define DNS provider abstraction for future providers.

**Acceptance:** Both connection methods can be registered independently without breaking existing website-domain workflows.

**PH-DOMAIN-01 acceptance record (2026-12-27): PASS.** The NS/TXT registration API and lifecycle states are implemented in a separate tenant-scoped connection model; migration 039 creates metadata only; optional site association is tenant-validated; hostname normalization and duplicate checks cover the existing website, mail and new connection registries; customer-only list/create routes are mounted; and the provider-neutral `DNSProvider` contract is defined. Existing website-domain code remains separate and the full control-plane suite, migration validation, compose validation, SDK import and image build passed in CI run [#651](https://github.com/purple-idiot/Picho/actions/runs/52058427862) at implementation commit `e4c0455cbd55a07a83c1e1752e50f65a62e792d3`. The provider abstraction contract and test were then added in commits `d1064e4ad8068492ee8ae98c864db0a5223d9283` and `bb9be4639b3e8b6fce76d7565d895edca8816ee7`; their CI is the next verification gate. No live migration, DNS operation or deployment was performed.

### PH-DOMAIN-02 — Cloudflare zone provisioning
- Integrate Cloudflare account-level zone creation.
- Create a dedicated zone for each customer domain.
- Retrieve assigned Cloudflare nameservers.
- Persist zone ID, nameservers and provisioning status.
- Make provisioning idempotent.
- Handle existing zones and provider errors safely.

**Acceptance:** Every eligible NS-mode domain receives its own Cloudflare zone and nameserver instructions.

**PH-DOMAIN-02 acceptance record (2026-12-27): PASS.** Migration 040 adds provider-zone metadata and provisioning attempt/error tracking; the Cloudflare adapter performs account-scoped exact-domain lookup before creation and returns assigned nameservers; the operator-only provisioning endpoint persists zone ID, nameservers, status and safe failure details, with idempotent reuse of an existing persisted zone; required account-scoped token configuration is documented and passed through Compose. CI run [#667](https://github.com/purple-idiot/Picho/actions/runs/52068775147) completed successfully at branch commit `927cf65562051befa8fae7a1648a29fed5fa7ab5`; control-plane tests, PostgreSQL migration validation, Compose validation, SDK import and immutable image build all passed. No live Cloudflare zone was created, no production migration was applied and no customer DNS was changed.

### PH-DOMAIN-03 — Default DNS record engine
- Publish initial website DNS records.
- Publish mail DNS records when mail hosting is selected.
- Support A, AAAA, CNAME, MX, TXT and SRV.
- Add TTL and DNS-only/proxy controls where appropriate.
- Track which records Picho originally provisioned.

**Acceptance:** Initial DNS setup is repeatable and does not duplicate records.

### PH-DOMAIN-03 acceptance record (2026-12-27): PASS.** CI run [#679](https://github.com/purple-idiot/Picho/actions/runs/52071593039) completed successfully at commit `5aa3e0c73a9ca4e9b7205b638049aca583ab4240`; all five jobs passed, including control-plane tests, SDK import, PostgreSQL migration/browser integration, Compose/mail-stack validation and immutable image publishing. Migration 041 tracks only records successfully created by Picho. The Cloudflare record engine supports A, AAAA, CNAME, MX, TXT and SRV, TTL and proxy controls, exact-record reuse, conflict refusal and DNS-only mail records. Provisioning is limited to NS-managed Cloudflare zones, rejects out-of-zone names, and gates mail records on mail-service readiness and verified mail-domain selection. Existing records reused by Picho are not claimed as Picho-managed. Invalid TTL is rejected before provider requests. No live Cloudflare zone or production DNS/customer data was changed.

### PH-DOMAIN-04 — Nameserver delegation and activation
- Display assigned nameservers in customer console.
- Check public NS delegation.
- Verify Cloudflare zone activation.
- Check DNS propagation and authoritative responses.
- Report pending, active and failed states.
- Automatically retry safe read-only checks.

**Acceptance:** Domain becomes active only after authoritative delegation and required DNS checks pass.

**PH-DOMAIN-04 acceptance record (2026-12-27): PASS.** Read-only activation checks verify Cloudflare zone activation, public NS delegation and authoritative SOA responses; lifecycle status and check history are persisted as pending, active or failed. Assigned nameservers and activation state are exposed through customer domain overview. A bounded background worker automatically retries only eligible pending NS/Cloudflare connections when checks are due; it performs no DNS writes. CI run [#693](https://github.com/purple-idiot/Picho/actions/runs/52074418921) passed all five jobs at fix commit `df75a8295c46195eb7b37f38ee1cbf3867ebbbb3`, including control-plane tests, Compose validation, PostgreSQL migration/browser validation, SDK import and immutable image publishing. No production DNS, Cloudflare zone configuration or customer data was changed.

### PH-DOMAIN-05 — Customer DNS record manager
- List all records for the customer's zone.
- Add new records.
- Edit existing records.
- Delete records with confirmation.
- Validate hostnames, types, values and priorities.
- Prevent modification of records belonging to another tenant.
- Record every change in an audit trail.

**Acceptance:** Customers can manage their DNS independently through Picho.

**PH-DOMAIN-05 acceptance record (2026-12-27): PASS.** Tenant-scoped customer APIs list, create, update and delete DNS records only within the assigned Cloudflare zone for NS-managed domains; TXT-managed domains are rejected before provider access. Hostnames and record values are validated, deletion requires explicit confirmation, and create/update/delete operations produce tenant/domain-scoped audit events. CI run [#708](https://github.com/purple-idiot/Picho/actions/runs/52075910120) passed all five jobs at commit `800c9f63083b5eb41150860c136b4a1d691af9bc`: control-plane tests, SDK import, PostgreSQL migration validation, Compose validation and immutable image publishing. No production DNS, customer data or deployment was changed.

### PH-DOMAIN-06 — Default DNS restoration and recovery
- Maintain a snapshot of Picho's initial defaults.
- Identify missing or modified defaults.
- Show differences before restoration.
- Restore selected records only after explicit customer confirmation.
- Never automatically restore customer-modified records.
- Preserve unrelated records and existing mail configurations.

**Acceptance:** Restore is selective, reversible and auditable.

**PH-DOMAIN-06 acceptance record (2026-12-27): PASS.** Migration 044 adds immutable snapshots for defaults newly created by Picho and a separate recovery audit trail. The default provisioner records original provider values and keeps a separate active provider-record ID so restoration can recreate a deleted default without changing its saved content. Customer preview classifies snapshots as unchanged, modified, missing or conflict; legacy Picho-managed records that predate snapshot capture are reported as unavailable and are never guessed or restored. Customer restore requires explicit confirmation and selected snapshot IDs; conflicts are refused rather than overwriting customer-created records. CI run [#720](https://github.com/purple-idiot/Picho/actions/runs/52076428188) passed all five jobs at commit `ff8763876c87ce2ec69fa972ceeb758eeba69cf5`, including control-plane tests, SDK import, PostgreSQL migration validation, Compose validation and immutable image publishing. No production DNS or customer data was changed.

### PH-DOMAIN-07 — External DNS / TXT verification
- Register domains without changing nameservers.
- Display Picho ownership TXT challenge.
- Provide website and mail DNS instructions.
- Verify DNS externally.
- Detect missing and conflicting records.
- Show configuration status without attempting to control external DNS.

**Acceptance:** Domains hosted with GoDaddy, Namecheap or other DNS providers can use Picho services without transferring DNS management.

**PH-DOMAIN-07 acceptance record (2026-12-27): PASS — ACCEPTED.** TXT onboarding provides customer-facing ownership instructions and read-only exact-value verification. DNS outcomes distinguish verified, missing, conflicting and temporarily unavailable answers; lifecycle updates are tenant-scoped and only TXT connections can use the route. Website routing guidance uses the configured public HTTPS ingress hostname and correctly distinguishes subdomain CNAME from apex ALIAS/ANAME or provider flattening; it fails closed if no safe target is configured. Existing mail DNS record and read-only status endpoints are exposed as the external-provider workflow; TXT mode does not call Cloudflare propagation or register with Brevo. CI run [#726](https://github.com/purple-idiot/Picho/actions/runs/52078024141) passed all five jobs at commit `48852aee0e7831c822df331a6a5104e4c47184eb`, including control-plane tests, SDK import, PostgreSQL migration/browser acceptance, Compose validation and immutable image publishing. No customer DNS, production data or deployment settings were changed.

### PH-DOMAIN-08 — DNS diagnostics and health monitoring
- Detect missing A, CNAME, MX and TXT records.
- Validate SPF, DKIM and DMARC.
- Detect duplicate SPF and DMARC records.
- Identify DNS propagation and delegation failures.
- Provide actionable diagnostics and timestamps.

**Acceptance:** Customers and operators can identify exactly what is misconfigured.

**PH-DOMAIN-08 acceptance record (2026-12-27): PASS — ACCEPTED.** Customer and operator APIs run read-only diagnostics for NS-managed and external/TXT domains. Checks cover A, AAAA, CNAME, MX and TXT records; SPF, DKIM and DMARC; duplicate SPF/DMARC; public nameserver delegation and authoritative SOA; website ingress routing; and public propagation against Cloudflare zone records. Results distinguish healthy, degraded, conflict and unavailable states with actionable detail and timestamps. Each run is saved in an append-only tenant-scoped history table. A bounded worker checks up to 25 eligible NS/TXT domains per poll, no more often than every five minutes, and never writes DNS records. CI run [#733](https://github.com/purple-idiot/Picho/actions/runs/52079373574) passed all five jobs at commit `cf46ecee76d99ecd9c0e28e79e1dad7881c98871`, including control-plane tests, migration validation, Compose validation and immutable image publishing. No production DNS, customer records or deployment settings were changed.

### PH-DOMAIN-09 — Brevo sender-domain onboarding
- Integrate Brevo API using a separate API credential.
- Register sender domains idempotently.
- Retrieve domain-specific verification and DKIM instructions.
- Provision the returned DNS records in Cloudflare-managed zones.
- Present DNS instructions for external DNS customers.
- Track verification and authentication status.
- Do not automatically authenticate a domain without explicit approval.

**Acceptance:** A mail-enabled domain can be registered with Brevo and its required DNS records prepared.

**PH-DOMAIN-09 implementation checkpoint (2026-12-27): COMPLETE — ACCEPTED.** Brevo API integration uses `PICHO_BREVO_API_KEY`, separate from the SMTP relay credential. Registration is GET-before-POST for idempotency; provider DNS instructions are validated and normalized. NS-managed domains use the assigned Cloudflare zone for add-only TXT preparation (exact reuse allowed; conflicts are surfaced, never overwritten). External/TXT domains receive customer DNS instructions only and are never sent to Cloudflare. Status refresh is read-only and persists fresh provider DNS status while preserving Cloudflare publication history. No Brevo authenticate call is made automatically.

**PH-DOMAIN-09 acceptance record (2026-12-27): PASS — ACCEPTED.** Brevo integration uses a dedicated `PICHO_BREVO_API_KEY` separate from SMTP relay credentials. Sender-domain registration is idempotent (GET-before-POST), provider DNS instructions are validated and normalized, and NS-managed domains receive add-only TXT preparation through their assigned Cloudflare zone with exact-record reuse and conflict reporting; TXT/external DNS domains receive instructions only and never trigger Cloudflare writes. Provider verification/authentication status is refreshable without DNS publication; refreshed provider DNS status is persisted while preserving the separate Cloudflare publication history. Automatic Brevo authentication is not invoked. CI run [#739](https://github.com/purple-idiot/Picho/actions/runs/52080688663) passed all five jobs at commit `6a8420e37bd7bddf3f168c91388db492106d5731` (control-plane tests, SDK import, PostgreSQL migration/browser validation, Compose validation and immutable image publishing). No production Brevo registration, production DNS change, customer-data mutation or deployment was performed.

### PH-DOMAIN-08 — DNS diagnostics and health monitoring
- Detect missing A, CNAME, MX and TXT records.
- Validate SPF, DKIM and DMARC.
- Detect duplicate SPF and DMARC records.
- Identify DNS propagation and delegation failures.
- Provide actionable diagnostics and timestamps.

**Acceptance:** Customers and operators can identify exactly what is misconfigured.

### PH-DOMAIN-09 — Brevo sender-domain onboarding
- Integrate Brevo API using a separate API credential.
- Register sender domains idempotently.
- Retrieve domain-specific verification and DKIM instructions.
- Provision the returned DNS records in Cloudflare-managed zones.
- Present DNS instructions for external DNS customers.
- Track verification and authentication status.
- Do not automatically authenticate a domain without explicit approval.

**Acceptance:** A mail-enabled domain can be registered with Brevo and its required DNS records prepared.

### PH-DOMAIN-10 — Standard DMARC policy
Default monitoring policy:
```
v=DMARC1; p=none; rua=mailto:rua@dmarc.brevo.com
```
- Use the exact Brevo API-provided DMARC requirements where applicable.
- Create the record only when none exists.
- Merge reporting addresses into an existing valid record when necessary.
- Preserve existing policies, tags and reporting destinations.
- Never create duplicate DMARC records.
- Flag malformed or conflicting records for operator review.

**Acceptance:** All newly onboarded mail domains receive a consistent, safe DMARC configuration without weakening existing customer policies.

**PH-DOMAIN-10 acceptance record (2026-12-27): PASS — ACCEPTED.** The standard DMARC workflow uses the approved monitoring policy for new records, preserves existing policy tags and reporting destinations when merging, refuses malformed or conflicting records, and prevents duplicate DMARC records. NS-managed domains use guarded Cloudflare updates with expected-content checks and per-domain transaction locking; external/TXT domains are inspected read-only and are never changed by Picho. CI run [#768](https://github.com/purple-idiot/Picho/actions/runs/52083409907) passed all five jobs at commit `31d58b184f0c23a8cc486031f3785a0635d968ba`, including control-plane tests, SDK import, PostgreSQL migration/browser acceptance, Compose validation and immutable image build/publish. No production DNS, customer data or deployment settings were changed.

### PH-DOMAIN-11 — Customer console and operator console
Customer experience:
- Add domain.
- Select NS or TXT.
- View nameservers and DNS instructions.
- View activation and verification status.
- Manage DNS records for Cloudflare-managed zones.
- Manage mail-domain integration.
- See diagnostics and audit history.

Operator experience:
- View all customer domains.
- Inspect Cloudflare zone and Brevo registration status.
- Retry failed provisioning.
- Review DNS conflicts.
- View audit events and integration failures.

**Acceptance:** Both consoles expose the complete domain lifecycle with correct tenant permissions.

**PH-DOMAIN-11 acceptance record (2026-12-27): PASS — ACCEPTED.** The customer console exposes NS/TXT domain registration, TXT ownership instructions and verification, NS nameserver and activation visibility, tenant-scoped diagnostics and history, NS-managed Cloudflare DNS record create/edit/delete with explicit deletion confirmation, DNS change audit, and mail integration status with Brevo actions restricted to NS-managed domains. The operator console exposes cross-tenant domain inventory, Cloudflare zone and nameserver state, NS provisioning/retry and activation checks, diagnostics and history, persisted Brevo status, and DNS change audit details including tenant, actor, outcome and provider error code. Customer DNS record operations remain tenant-scoped; the operator audit endpoint is operator-only and scoped to the selected domain. Existing website-domain workflows remain separate. CI run [#794](https://github.com/purple-idiot/Picho/actions/runs/52089077873) passed all five jobs at commit `7191b207d230b573af7045fcd238d61c1c190821`: control-plane tests, Compose validation, SDK import, PostgreSQL migration/browser acceptance, and immutable image build/publish. Browser acceptance exercised TXT and NS customer registration, TXT instructions, operator inventory and the operator DNS audit panel. No production DNS, customer records, database or deployment settings were changed.

### PH-DOMAIN-12 — Security, integration testing and independent acceptance
- Tenant isolation and authorization testing.
- Cloudflare API failure and retry testing.
- Brevo API failure and retry testing.
- NS propagation and external TXT testing.
- DNS conflict and restoration testing.
- Concurrency and idempotency tests.
- Audit-log verification.
- No-secret logging checks.
- Backup and rollback procedures.
- Independent acceptance review.

**Acceptance:** All tests pass, no customer data is lost or overwritten, and the release is approved.

## Dependency and release gates

1. PH-DOMAIN-01 through 04: NS onboarding works in a controlled test zone.
2. PH-DOMAIN-05 through 08: DNS management and external DNS workflows pass.
3. PH-DOMAIN-09 and 10: Brevo and DMARC integration passes.
4. PH-DOMAIN-11 and 12: Full acceptance before production rollout.

## Continuation checkpoint

This section is the authoritative handoff point when a chat/session ends or context overflows.

- Repository: `purple-idiot/Picho`
- Branch: `feature/picho-hosting`
- `main`: must remain untouched.
- Programme: PH-DOMAIN
- Current milestone: PH-DOMAIN-11 — IN PROGRESS; PH-DOMAIN-01 through PH-DOMAIN-10 accepted COMPLETE on 2026-12-27.
- PH-DOMAIN-01 through PH-DOMAIN-03 acceptance records and implementation details are documented above.
- PH-DOMAIN-04 includes read-only Cloudflare activation, public NS delegation and authoritative SOA checks; persisted pending/active/failed status and history; customer overview visibility; and a bounded automatic retry worker for eligible pending NS connections.
- PH-DOMAIN-04 acceptance CI run #693 passed all five jobs at commit `df75a8295c46195eb7b37f38ee1cbf3867ebbbb3`: https://github.com/purple-idiot/Picho/actions/runs/52074418921
- PH-DOMAIN-05 acceptance CI run #708 passed all five jobs at commit `800c9f63083b5eb41150860c136b4a1d691af9bc`: https://github.com/purple-idiot/Picho/actions/runs/52075910120
- PH-DOMAIN-06 acceptance: CI run #720 passed all five jobs at `ff8763876c87ce2ec69fa972ceeb758eeba69cf5`: https://github.com/purple-idiot/Picho/actions/runs/52076428188
- PH-DOMAIN-06 implementation: immutable default snapshots for newly created records, customer preview/classification, explicit selected restore and separate recovery audit. Legacy records without a trustworthy initial snapshot are not restored.
- PH-DOMAIN-07 acceptance: website routing guidance, mail DNS endpoint guidance, read-only exact TXT verification and missing/conflict/unavailable status reporting; CI #726 passed all five jobs at `48852aee0e7831c822df331a6a5104e4c47184eb`: https://github.com/purple-idiot/Picho/actions/runs/52078024141
- PH-DOMAIN-08 acceptance: read-only customer/operator DNS diagnostics, append-only timestamped history, and bounded periodic worker for NS/TXT domains; CI #733 passed all five jobs at `cf46ecee76d99ecd9c0e28e79e1dad7881c98871`: https://github.com/purple-idiot/Picho/actions/runs/52079373574
- PH-DOMAIN-09 acceptance: CI #739 passed all five jobs at `6a8420e37bd7bddf3f168c91388db492106d5731`: https://github.com/purple-idiot/Picho/actions/runs/52080688663. Brevo sender-domain registration, add-only NS DNS preparation, TXT-mode instructions, status refresh persistence and preservation of publication history are accepted. No automatic Brevo authentication or production DNS writes.
- PH-DOMAIN-10 acceptance: safe standard DMARC policy workflow accepted; CI #768 passed all five jobs at `31d58b184f0c23a8cc486031f3785a0635d968ba`: https://github.com/purple-idiot/Picho/actions/runs/52083409907. Existing policy tags/reporting destinations are preserved, malformed/conflicting records are refused, and TXT-mode DNS remains read-only.
- PH-DOMAIN-11 implementation: customer DNS connections page supports NS/TXT registration, TXT instructions and verification, NS nameserver visibility, diagnostics/history and Cloudflare DNS record operations; operator page supports domain inventory, NS zone provisioning/retry, activation checks and diagnostics/history. Existing legacy website-domain registration remains intact. Existing mail console exposes customer Brevo sender registration/status refresh and operator Brevo status refresh.
- PH-DOMAIN-11 CI checkpoint: run #768 passed all five jobs at commit `31d58b184f0c23a8cc486031f3785a0635d968ba`: https://github.com/purple-idiot/Picho/actions/runs/52083409907. The earlier browser regression in run #767 was fixed by separating the new DNS connections page from the existing customer Domains page.
- Next action: finish PH-DOMAIN-11 functional review against its full acceptance criteria, close any UI/API contract gaps, then update the roadmap and tracker only after verification.
- PH-DOMAIN-05 added tenant-scoped record management and audit APIs, Cloudflare record mutation methods, migration 043 and focused validation tests. No production Cloudflare zones, DNS records, Brevo domains, customer data, database rows, production secrets or deployment settings were changed by PH-DOMAIN-05.
- Before resuming, fetch the latest branch HEAD and this tracker. Do not rely on a remembered commit SHA if the branch has advanced.
- Update this file's status and checkpoint after each accepted milestone. The webpage is a read-only view of this Git-tracked source of truth.

## Resume instruction

Resume PH-DOMAIN from this checkpoint. Re-read this roadmap, verify the current branch and HEAD, inspect the current milestone's implementation and tests, and continue only within the approved milestone. Do not add scope, skip milestones, modify `main`, or make production DNS/customer-data changes without the required explicit authorisation and safeguards.
