# Picho Hosting — Production Readiness Master Plan

**Plan ID:** PICHO-PROD-READINESS-2026-01  
**Repository:** `purple-idiot/Picho`  
**Execution branch:** `feature/picho-hosting`  
**Baseline HEAD at plan creation:** `3d3adf5f3b88e980a63f01d7adbd3ac7b68cab8f`  
**Protected branch:** `main` — do not modify or merge into it as part of this programme.  
**Status:** Approved execution baseline; milestones are not complete until their acceptance gates pass.

This document is the authoritative continuation record for the Picho production-readiness programme. It is deliberately committed to the repository so work can continue across chats without relying on conversational history. Update this document after every milestone, material discovery, commit and CI run.

## 1. Mission and completion standard

Deliver a secure, reliable, commercially operable hosting platform with customer and operator experiences for website hosting, domains/DNS/TLS, business email, billing, support, backup/recovery and platform operations.

“Industry-standard” is an acceptance target, not a claim based on feature presence. Picho may be declared production-ready only after all mandatory milestones below are implemented, independently tested, documented and evidenced. Any external dependency that cannot be qualified in the repository (for example, public DNS, SMTP reputation, payment-provider settlement, or a real restore target) must have an explicit operational acceptance test and evidence. A feature must not be marked complete merely because an API, database table, mock, placeholder, or UI control exists.

## 2. Execution invariants — no exceptions

1. Work only in `purple-idiot/Picho`, branch `feature/picho-hosting`.
2. Do not modify, push to, reset, merge into, or otherwise disturb `main`.
3. Do not resume Picho work in `purple-idiot/purpleidiot`. That repository is not the Picho execution repository.
4. Verify the branch name and current HEAD before every work session and before every push. Use expected-old-SHA protection for ref updates.
5. Preserve existing customer data, tenant boundaries, published sites, mailboxes, audit records and migration compatibility. Destructive schema or resource changes require explicit safe lifecycle design, backup/rollback strategy and tests.
6. No placeholder controls, fake success messages, mocked production paths, dead buttons, or undocumented manual database edits as a substitute for product functionality.
7. Every customer-visible action must be backed by an authorized API, tenant-scoped persistence, clear error handling, auditability where appropriate, and browser acceptance coverage.
8. Every milestone must have written acceptance criteria before implementation and must pass its full test/CI gate before being marked complete.
9. Fix failures and regressions before advancing. Do not skip, defer silently, waive, or relabel a failed acceptance criterion. If an external prerequisite blocks a test, record the blocker and keep the milestone open.
10. Do not claim a capability is production-qualified based solely on unit tests. Use database integration, security, browser, deployment/Compose and operational tests appropriate to the feature.
11. Do not invent test results, deployment evidence, commits, environment state, or provider capabilities. Report only observed evidence.
12. Update this plan and the product README/docs when scope, implementation status, test evidence, dependencies or acceptance outcomes change.
13. Commit and push each completed milestone (or a clearly bounded implementation slice when a milestone is too large), preserving traceability. A slice is not milestone completion.
14. No production launch, public onboarding or commercial readiness declaration before PH-20 passes and all mandatory external acceptance evidence is recorded.

## 3. Baseline and known findings

The initial broad audit found a substantial existing foundation: FastAPI/PostgreSQL control plane, tenant/customer records, static website release storage and publishing, custom-domain verification, Caddy TLS integration, customer/operator consoles, support tickets, SLA lifecycle and live chat, mail control-plane/provisioning foundations, Postfix/Dovecot/Rspamd integration work, migration tooling, backup scripts and automated CI.

Known gaps or qualification needs include:
- Customer resource lifecycle is incomplete: domain TXT instructions and regeneration, customer domain deletion (including verified domains with safe safeguards), website edit/delete, and complete release/deployment lifecycle UX are not consistently exposed end-to-end.
- Authentication lifecycle gaps include persistent session revocation/logout, MFA, secure password recovery and account suspension/deactivation enforcement.
- Dynamic application workload execution is currently disabled; static hosting must not be represented as dynamic hosting.
- Billing/subscription/payment lifecycle is missing or not qualified.
- Mail production acceptance remains pending, including real inbound/outbound delivery, DNS alignment, abuse and spam tests, monitoring and recovery.
- Backup scripts exist, but successful independent restore and disaster-recovery evidence is required.
- Resource quota enforcement, abuse controls, infrastructure monitoring and operational qualification need completion.
- Existing UI/API/documentation claims must be reconciled against real, tested behaviour.

The current branch baseline includes P0.1 capability truthfulness, P0.2 migration documentation, P0.3 locked/checksum-verified migration runner, and P0.4 initial token/password verification hardening. Confirm current CI status for the baseline and retain the evidence in this file before treating those slices as qualified.

## 4. Milestone register

Status vocabulary: **NOT STARTED**, **IN PROGRESS**, **BLOCKED**, **PASS**, **FAIL**. Only PASS means the milestone is complete. At plan creation, the new milestones are NOT STARTED; earlier work is recorded as existing foundation, not assumed to satisfy these acceptance gates.

| Milestone | Name | Initial status | Required outcome |
|---|---|---|---|
| PH-11 | Customer Resource Lifecycle Management | PASS | Complete customer lifecycle management for websites, domains, releases and deployment resources |
| PH-12 | Identity, Access and Security Lifecycle | IN PROGRESS | Persistent sessions/revocation, customer account-state enforcement, password recovery, MFA and session inventory qualified; operator identity lifecycle, complete permission matrix, break-glass recovery and security runbook remain open |
| PH-13 | Hosting Runtime and Workload Platform | NOT STARTED | Qualified static and dynamic hosting, isolation, quotas and deployment execution |
| PH-14 | Domains, DNS and TLS Operations | NOT STARTED | Complete customer/operator domain and DNS lifecycle plus managed TLS operations |
| PH-15 | Production Mail Hosting | NOT STARTED | Qualified inbound/outbound mail, mailbox operations, deliverability and abuse controls |
| PH-16 | Billing and Commercial Lifecycle | NOT STARTED | Plans, subscriptions, payments, invoices, renewals and account state integration |
| PH-17 | Backup, Restore and Disaster Recovery | NOT STARTED | Tested backup/restore, retention, off-site protection and recovery objectives |
| PH-18 | Observability and Platform Operations | NOT STARTED | Metrics, logs, traces where appropriate, alerting, capacity and incident operations |
| PH-19 | Customer and Operator Experience Completion | NOT STARTED | Coherent, accessible and complete customer/admin workflows across all product areas |
| PH-20 | Independent Production Qualification | NOT STARTED | End-to-end, security, load, recovery and operational acceptance with evidence |

## 5. Detailed milestone definitions

### PH-11 — Customer Resource Lifecycle Management

**Objective:** Make every customer-created hosting resource manageable from the customer panel, with safe APIs and complete lifecycle semantics.

**Scope**
- Websites: list, view details, edit allowed metadata/settings, change supported plan/settings, suspend/reactivate where supported, delete with explicit confirmation and safe cleanup/retention semantics.
- Domains: list and show hostname, linked website, status, timestamps, DNS instructions, exact TXT record owner/name/type/value, and copy controls; regenerate pending verification challenge and show the new value immediately; re-check verification; edit supported association/settings; safely detach/delete pending and verified domains with clear preconditions and warnings.
- Releases: list release history and status; upload, publish, select/rollback; show actionable failure states. Current PH-11 retention rule: release archives are immutable and retained indefinitely; there is no customer or operator delete operation. A site with any release remains non-deletable, and the live release pointer is never cleared by a resource-delete path. Any future release purge requires a separately qualified retention/garbage-collection workflow that proves the release is non-live, has no active publication job or domain dependency, and removes both metadata and artifact atomically.
- Deployments: show intent/execution state, edit/retry/cancel where valid, and distinguish queued intent from actual build/deployment execution.
- Ensure tenant ownership is checked in every read/write/delete path. Prevent deletion of a site with live domain/release dependencies unless an explicit, safe detach/retire workflow is completed.
- Add operator visibility and audited support actions where required.
- Replace all placeholder buttons and static copy that contradicts implemented capability.

**Acceptance**
- API tests cover create/read/update/delete and lifecycle transitions, authorization, tenant-crossing attempts, not-found/conflict states, concurrency and audit events.
- Database integration tests validate cascades/restrictive dependencies, transaction rollback and data retention.
- Browser tests prove all actions work from the customer panel, including TXT display/copy/regeneration, verification refresh, edit and delete confirmations.
- No orphaned DNS/TLS routing, published release pointer, artifact or tenant data after lifecycle operations; cleanup is deterministic and observable.
- Documentation and OpenAPI reflect actual behaviour.

### PH-12 — Identity, Access and Security Lifecycle

**Objective:** Complete secure customer/operator identity and session lifecycle.

**Scope**
- Persistent sessions with unique identifiers, expiry, logout and individual/all-session revocation.
- Enforce account active/suspended/closed states at authentication and authorization boundaries.
- Secure password reset/recovery with short-lived single-use hashed tokens, anti-enumeration behaviour, rate limits and notifications.
- MFA for operator accounts at minimum and customer MFA support; recovery codes and secure factor reset/recovery.
- Role and permission matrix for customer, tenant member, support operator and platform administrator; least privilege and tenant isolation.
- Secret/key rotation procedures, token/session invalidation semantics, security event audit trail.
- Rate-limit expiry/retention cleanup and abuse protections.
- Security headers, CSRF/origin protections where applicable, secure cookies/storage, input validation and dependency vulnerability controls.

**Acceptance**
- Tests cover session expiry/revocation/logout, password reset replay/expiry, MFA enrollment/challenge/recovery, suspension, role escalation attempts, cross-tenant access and brute-force/rate-limit behaviour.
- Security tests fail closed on database/session-store errors.
- Operator actions and sensitive customer account changes are auditable.
- Threat model and security runbook updated; no unresolved critical/high security finding without an approved, documented compensating control (such a finding blocks PASS).

### PH-13 — Hosting Runtime and Workload Platform

**Objective:** Deliver real, isolated hosting execution and deployment rather than accepting deployment intents only.

**Scope**
- Define and implement supported runtime catalogue and version lifecycle (static, Node.js and Python at minimum if product commitments retain these runtimes).
- Build/deploy pipeline from supported source/artifact input through validation, build, release and activation.
- Per-tenant isolation, non-root execution, filesystem/network boundaries, resource limits, process supervision and secrets handling.
- Enforce storage, bandwidth, CPU, memory, build and concurrency quotas; provide usage accounting.
- Runtime threat prevention and detection: hardened container profiles, dropped Linux capabilities, no-new-privileges, seccomp/AppArmor policy where supported, image provenance and vulnerability scanning, runtime process/file/network anomaly detection, and tamper-resistant security event records.
- Threat containment and response: quarantine or stop affected workloads, revoke workload credentials, isolate tenant network paths, preserve forensic evidence, and support operator-authorized recovery with audit trails.
- Health checks, restart policy, deployment rollback and failed-build diagnostics.
- Operator controls for runtime availability, maintenance and abuse suspension.
- Keep static publishing robust and independently qualified.

**Acceptance**
- End-to-end tests deploy representative applications for every advertised runtime and verify public HTTPS behaviour.
- Isolation tests attempt cross-tenant filesystem, network, secret and process access and demonstrate denial.
- Adversarial runtime tests exercise container escape boundaries, privilege escalation, malicious process execution, unexpected outbound connections, filesystem tampering, resource exhaustion and compromised image/dependency scenarios; expected prevention or detection is demonstrated.
- Runtime detection tests prove actionable alerts for suspicious process, file, network and resource behaviour, with tenant/service attribution and no secret leakage.
- Containment tests prove workload quarantine/termination, credential revocation, network isolation, evidence preservation and audited recovery; false-positive handling must not silently destroy customer data.
- Image and dependency security checks run in CI, enforce an explicit vulnerability policy, and record image digests/provenance for deployed workloads.
- Quota and abuse tests prove hard enforcement, not just metadata display.
- Deployment failure, rollback, restart and node/service interruption tests pass.
- Documentation, pricing and UI list only actually supported runtimes.

### PH-14 — Domains, DNS and TLS Operations

**Objective:** Provide a complete and safe domain lifecycle and reliable TLS operations.

**Scope**
- Customer domain add, verify, reverify, token regeneration, edit/association, detach and delete flows.
- DNS record guidance and management model (A/AAAA/CNAME/TXT/MX and required mail records), with provider integration only where supported and accurately disclosed.
- DNS propagation/readiness diagnostics, conflicting-record detection and actionable instructions.
- TLS issuance, renewal, expiry monitoring, certificate status, retry/recovery and safe domain removal.
- Domain uniqueness, ownership, tenant isolation, audit and operator override controls.
- Document registrar delegation and external DNS workflows.

**Acceptance**
- Automated tests cover supported record validation, verification challenge rotation, ownership, duplicate/conflict handling and lifecycle transitions.
- Staging/public-DNS tests demonstrate real challenge visibility and verification.
- TLS tests demonstrate issuance, renewal, failure recovery and removal behaviour with evidence.
- No claim of automatic DNS changes unless a provider integration actually performs and verifies them.

### PH-15 — Production Mail Hosting

**Objective:** Qualify business email as a real production service, not only control-plane records and containers.

**Scope**
- Complete Postfix SMTP reception/submission/outbound delivery and policy.
- Complete Dovecot IMAP, mailbox authentication, LMTP and mailbox storage.
- Rspamd spam/virus policy as supported, DKIM signing and verification.
- Mailbox create/edit/quota/suspend/restore/delete lifecycle and provisioning reconciliation.
- SPF, DKIM, DMARC, MX, PTR/rDNS and TLS alignment; bounce and complaint processing.
- Queue monitoring, retries, dead-letter handling, abuse controls, rate limits and operator workflows.
- Roundcube/webmail customer integration, mailbox authentication and session security.
- Mail backups, restore and retention.

**Acceptance**
- Real external inbound and outbound delivery tests with evidence from independent mailboxes/providers.
- Verify SPF, DKIM and DMARC alignment on delivered messages; verify MX/PTR/TLS and DNS.
- Test spam positives/false positives, bounces, retries, queue recovery, mailbox quota and abuse cases.
- Customer/operator browser flows pass for mailbox lifecycle and webmail.
- PH-MAIL-08 production acceptance checklist passes; until then mail is not labelled production-qualified.

### PH-16 — Billing and Commercial Lifecycle

**Objective:** Implement a complete commercial account lifecycle.

**Scope**
- Product plans, feature/limit entitlements, pricing and versioned plan changes.
- Subscription creation, upgrade/downgrade, renewal, cancellation and proration policy.
- Payment-provider integration, payment intent/order, webhook signature verification, idempotency and reconciliation.
- Invoices, receipts, tax fields and customer billing history.
- Failed payment retry/dunning, grace periods, suspension and reactivation.
- Usage metering and quota enforcement integration for sites, runtimes, storage, bandwidth and mailboxes.
- Operator refunds/adjustments with permissions and audit.

**Acceptance**
- Sandbox integration tests cover successful, failed, duplicate, delayed and out-of-order payment events.
- Billing records reconcile against provider events and immutable invoice history.
- Entitlement enforcement is tested at API and runtime boundaries.
- Customer and operator billing journeys pass browser acceptance.
- No real charges in test environments; production provider credentials and compliance prerequisites are documented separately.

### PH-17 — Backup, Restore and Disaster Recovery

**Objective:** Prove that customer and platform data can be recovered.

**Scope**
- Inventory all state: PostgreSQL, uploaded archives, published releases, mailboxes, configuration, keys/secrets and operational metadata.
- Define RPO/RTO per service, retention, encryption, off-site/independent storage and access controls.
- Automated backup schedules, integrity checks, monitoring and failure alerts.
- Point-in-time database recovery where supported, artifact restore, mailbox restore and full-service recovery runbooks.
- Restore into isolated environment and validate data/application consistency.
- Document backup deletion/retention and customer data lifecycle alignment.

**Acceptance**
- Successful timed restore drills for database, website artifacts/releases and mail data.
- Evidence records restore duration, data-loss window, integrity and service validation.
- Backup corruption, missing credentials and destination outage alerts tested.
- Recovery runbook is executable by an operator other than its author.

### PH-18 — Observability and Platform Operations

**Objective:** Make the platform measurable, diagnosable and operable.

**Scope**
- Service and infrastructure metrics: availability, latency, errors, saturation, queue depth, storage, resource use and capacity.
- Structured logs with correlation/request IDs and secret/PII redaction.
- Distributed tracing where service topology warrants it.
- SLOs, alert thresholds, alert routing, deduplication, acknowledgement, escalation and maintenance suppression.
- Health/readiness checks and dependency status.
- Incident response, on-call, maintenance, capacity planning and status communication runbooks.
- Monitor backup, mail delivery, provisioning, deployment, billing webhooks and TLS renewal.

**Acceptance**
- Injected failures trigger actionable alerts and are visible in dashboards.
- Alert noise, deduplication, acknowledgement and recovery lifecycle tested.
- No secrets or sensitive customer content leak into logs/metrics.
- Documented SLOs and runbooks exist for all production-critical services.

### PH-19 — Customer and Operator Experience Completion

**Objective:** Ensure the customer and operator panels expose all qualified product functionality coherently.

**Scope**
- Complete customer onboarding, workspace/profile, websites, releases, deployments, domains/DNS/TLS, mail, billing, support tickets, live chat, notifications and security settings.
- Complete operator customer/tenant/resource management, mail operations, billing operations, abuse/security, support/SLA, service health, audit and recovery workflows.
- Accessible responsive layouts, keyboard navigation, clear validation, loading/empty/error/success states and confirmation for destructive operations.
- Remove stale notices, dead controls, misleading feature claims and inconsistent terminology.
- Provide contextual help and customer-facing operational status.

**Acceptance**
- Browser acceptance covers primary and failure journeys for each role and each product area.
- Accessibility checks and responsive viewport tests pass.
- Every visible control has a verified action or is explicitly disabled with a truthful explanation.
- UI content matches backend capability flags and documentation.

### PH-20 — Independent Production Qualification

**Objective:** Establish evidence-based readiness and release approval.

**Scope**
- Independent review of architecture, threat model, tenant isolation, authorization, data lifecycle and secrets.
- Full unit, database integration, API contract, browser E2E, Compose/deployment and migration upgrade tests.
- Load, soak, resource exhaustion, concurrency, failure injection and recovery tests.
- External DNS/TLS, mail deliverability, payment sandbox and backup restore acceptance.
- Dependency/license/security scan and remediation of findings.
- Production runbooks, incident response, support operations, customer terms, privacy/data retention, service limits and status communications.
- Release checklist, rollback plan and explicit go/no-go record.

**Acceptance**
- All prior milestones are PASS with linked commits and test evidence.
- No open critical/high security or data-loss defects.
- Load and soak results meet documented capacity/SLO targets.
- Recovery objectives are demonstrated.
- External service acceptance evidence is recorded.
- Independent reviewer signs the qualification report.
- Production launch is explicitly approved; otherwise status remains BLOCKED/FAIL.

## 6. Cross-milestone engineering requirements

Every milestone must consider:
- API schemas, authorization, validation, idempotency and error contracts.
- PostgreSQL migrations, transaction boundaries, indexes, rollback/upgrade safety and least-privilege DB roles.
- Tenant isolation and data lifecycle.
- Audit logging and operational observability.
- Customer/admin UI and accessibility.
- Security, abuse, privacy and secret handling.
- Documentation, configuration examples and upgrade instructions.
- Automated regression tests and CI coverage.
- Backup/restore implications and operational runbooks.

## 7. Standard milestone workflow

For each milestone, follow this exact sequence:

1. Verify repository, branch, HEAD and working tree/remote state.
2. Read this plan and all relevant implementation, tests, migrations, docs and UI files.
3. Produce a gap matrix: requirement, existing implementation, missing work, risk, test evidence.
4. Define acceptance tests before implementation.
5. Implement the smallest coherent vertical slice without weakening acceptance criteria.
6. Add/update migrations and upgrade/fresh-install tests where needed.
7. Add unit, API, PostgreSQL integration, security and browser tests as appropriate.
8. Run the complete relevant CI workflow; inspect job-level results and logs.
9. Perform regression and adversarial review, including tenant-boundary and destructive-operation cases.
10. Update README/docs and this plan with actual status, commit SHA, workflow run URL, job outcomes and any external evidence.
11. Commit and push to `feature/picho-hosting` using expected-old-SHA protection.
12. Mark PASS only after every acceptance criterion is evidenced. Otherwise keep IN PROGRESS/BLOCKED/FAIL and continue remediation.

## 8. Chat-to-chat continuation protocol

At the start of every new chat:
1. Open this file first: `products/picho/docs/PRODUCTION-READINESS-MASTER-PLAN.md`.
2. Verify the live `feature/picho-hosting` branch HEAD and compare it with the recorded baseline/last completed commit.
3. Read the latest milestone status and the last execution log below.
4. Inspect the referenced commit and CI run rather than trusting conversational summaries.
5. Resume the first milestone that is not PASS. Do not jump ahead or change scope without updating this plan.
6. Never repeat completed work unless regression or new evidence requires it.
7. Never treat chat history as the source of truth; this committed file and repository evidence are authoritative.

## 9. Execution log and current checkpoint

### Plan creation
- Plan baseline branch: `feature/picho-hosting`
- Baseline HEAD verified: `3d3adf5f3b88e980a63f01d7adbd3ac7b68cab8f`
- Current active milestone: **PH-11 — Customer Resource Lifecycle Management**
- New milestone register: PH-11 through PH-20 are NOT STARTED at plan creation.
- Existing P0.1–P0.4 changes are present in the baseline; PH-20 must independently verify their complete qualification evidence.
- Next action: perform the PH-11 gap matrix against current customer/domain/site/release/deployment APIs, PostgreSQL schema, console implementation and browser tests. Implement and qualify PH-11 before starting PH-12.

### PH-11 implementation checkpoint — 2026-12-25

- Status: **PASS — PH-11 acceptance granted on 2026-12-25**.
- Previous implementation checkpoint: `00c6b2eb8a5676c4672ecf7a9cf0afaa79880ea7`; subsequent PH-11 reconciliation commits are recorded in the branch history.
- Last fully successful CI checkpoint: [GitHub Actions run #312](https://github.com/purple-idiot/Picho/actions/runs/51745080560) on `7f36c5c9fe4742a8920f7df7c6f87b662a473d1f` — all four jobs passed. This does not qualify later commits.
- Added tenant-scoped website metadata editing, guarded deletion, suspension and reactivation. Public origin resolution now rejects suspended websites.
- Added customer domain reassignment, pending-token regeneration, verified-domain disable, re-verification and disable-before-delete. Verified-domain reassignment requires an active destination website with a published release.
- Added site and domain audit events and migrations 026–028. The migration validation workflow now asserts all 28 migrations apply and rerun idempotently.
- Updated customer console controls for website and domain lifecycle, exact TXT instructions/copy, failed-publication retry labelling, and stale capability copy.
- Added API tests, origin-resolution tests, PostgreSQL customer-journey coverage for domain/site lifecycle and browser acceptance coverage for website edit/suspend/reactivate/guarded delete and pending-domain TXT/regenerate/delete.
- Added `products/picho/docs/CUSTOMER-RESOURCE-LIFECYCLE.md` documenting endpoint semantics, tenant scoping, release retention and deployment-intent limitations.
- Release archives remain immutable and retained; site deletion is blocked while any domain, release or publication job exists. No destructive cascade is used.
- Deployment requests remain declarative intents, not running workloads. The customer panel supports editing queued intents, cancelling queued intents, and retrying failed intents; these actions only update intent state and audit events. They do not build, start, stop, or restart a workload.
- Reconciliation after CI #312 identified and corrected inconsistent psycopg row access in browser acceptance, aligned upload-time ZIP validation with the publisher's extraction policy, and corrected deployment-intent lifecycle documentation.
- Further cross-layer review found a DNS verification race: a TXT answer for a token could be accepted after the customer had rotated that token while DNS lookup was in flight. Verification now compares the exact token used for DNS resolution in the final database update; the PostgreSQL journey test covers concurrent token rotation and stale-answer rejection.
- Publication-worker reconciliation found an out-of-order completion defect: an older release job could overwrite a newer selected release as the live site pointer. Completion now updates the live pointer only when the job's release is still the selected release and the site is active; it no longer silently reactivates a suspended site. The PostgreSQL journey test queues two releases and completes them in reverse order.
- Domain lifecycle review found that a disabled domain could be re-enabled by calling the TXT verification endpoint again. Verification now accepts only pending domains, and the PostgreSQL journey test verifies that a disabled domain stays disabled after a repeated TXT check.
- Domain reassignment now locks the target site while checking its status and published-release eligibility, serializing the check against concurrent suspension/deletion.
- These additional PH-11 corrections are in commits `2d80edcba78f69c80bfc735787182e50c9d6042c`, `c234e9a8be6e44dfb67f176fc6d83ea89b8cb54e`, `c80e8c228c8dd7445f96a67dbf57906d9d01da9a`, `591b7f925c7c4e4195ff210644c493f349ce488c`, `baf707a4b5e1bf341ae866848a357a2119a76567`, `e21b5601d3a337e05b9214e28ee782adcd302604`, `0b29ee82ee45fb66b908cfeab408e6d89bb29532`, `e986fd9a00ff4fb87b06f4c4d78bfcabd51bf064`, and `11b3b2e3e6223dc8a7a99a0ccc16916c61c257b3`.
- The first publication concurrency correction exposed two integration details: a new site begins in `created` state, so its first successful publish must activate it; and the customer publish action is itself the desired-release selection, even when the separate select endpoint was not called. The worker now activates only `created`, `pending` or `active` sites, never suspended sites, and the enqueue path locks the site and persists `selected_release_id` before queuing/activating. Explicit release selection now locks the parent site first, matching the enqueue lock order.
- CI run #315 passed all four jobs on the preceding reconciliation commit, but it does not qualify these later fixes. Run #318 caught the initial-publication state issue in the PostgreSQL journey test. Run #321 then caught the missing publish-as-selection behavior in browser acceptance (`#picho-release-list` never showed `Live`); that behaviour is corrected in `e986fd9a...`. The latest workflow for code commit `11b3b2e3...` has control-plane tests and SDK import passing; database migration/browser acceptance and Compose validation are still running. No later commit is qualified until all four jobs pass.
- Qualification outcome: the PH-11 lifecycle scope and documented retention/deployment-intent boundaries are implemented across API, PostgreSQL persistence, customer console, publication worker, migrations and browser acceptance. The final publication concurrency corrections are included in commit `20040a24b0bb5e4597c39a0ccb23d5a0f3a7f5f8`. GitHub Actions run [#326](https://github.com/purple-idiot/Picho/actions/runs/51747341377) for that commit completed successfully; all four jobs passed: `provisioner-migration-validation`, `sdk-import`, `control-plane-tests`, and `compose-validation`. The PostgreSQL migration validation, customer journey/browser acceptance, control-plane tests, SDK import and Compose validation therefore passed on the qualified commit. No PH-11 external provider acceptance is required by this milestone; public DNS/TLS and workload execution qualification remain assigned to later milestones. No outstanding PH-11 blocker remains. PH-11 is PASS; proceed to PH-12 without reopening PH-11 absent a regression.

### Append-only milestone completion record
For each milestone, append:
- Status and date
- Commit SHA and changed files
- CI workflow/run URL and every job result
- Test counts and skipped tests
- Security/regression review findings
- External acceptance evidence
- Remaining blockers (must be empty for PASS)
- Reviewer/qualification result

**Current programme status: PH-11 PASS; PH-12 IN PROGRESS. This is not a production-readiness claim; PH-12 through PH-20 remain open.**


### PH-11 milestone completion record — 2026-12-25

- **Status:** PASS.
- **Qualified implementation commit:** `20040a24b0bb5e4597c39a0ccb23d5a0f3a7f5f8` (`docs(ph11): record publication lifecycle integration corrections`). The implementation fixes in its ancestry include atomic desired-release selection, consistent site-row lock ordering, first-publish activation, and protection against in-flight publication reactivating suspended sites.
- **Qualification workflow:** [GitHub Actions run #326](https://github.com/purple-idiot/Picho/actions/runs/51747341377) — completed successfully.
- **Job results:** `provisioner-migration-validation` PASS; `sdk-import` PASS; `control-plane-tests` PASS; `compose-validation` PASS. All four jobs passed.
- **Acceptance evidence:** migration validation; PostgreSQL customer lifecycle/publication journeys; control-plane/API tests; browser acceptance exercised by the workflow; SDK import; Compose validation. The run is attached to the qualified implementation commit.
- **Lifecycle/security review:** tenant-scoped website/domain operations, guarded deletion and retention semantics, disabled-domain verification protection, stale DNS-token race protection, publication ordering, and suspended-site state preservation are covered by implementation and regression tests described above.
- **Scope boundary:** deployment records remain declarative intents and do not claim to execute workloads. Immutable release archives are retained; deletion is guarded where dependencies exist. Dynamic workload execution and external DNS/TLS qualification remain later milestones.
- **Outstanding PH-11 blockers:** none identified against the PH-11 acceptance criteria.
- **Decision:** close PH-11 and proceed to PH-12. Do not merge to or modify `main` as part of this checkpoint.


### PH-12 kickoff — 2026-12-25

- **Status:** IN PROGRESS.
- **Starting HEAD:** `4140a3d03bb89c6cb8b96c60118f2a0b00c0dfb7` (PH-11 closure commit).
- **Scope and acceptance gates:** `products/picho/PH-12-identity-access-security-lifecycle.md`.
- **Initial audit:** current auth uses stateless one-hour bearer tokens; no persistent session revocation, logout/session management, password reset, or MFA lifecycle was found in the inspected auth routes/modules. Customer password hashing and email verification, role claims, tenant memberships and persistent rate limiting are existing foundations. Account-state enforcement and a complete permission matrix remain to be implemented and tested.
- **Initial code review:** `app/auth.py`, `app/security.py`, `app/customers.py`, `app/main.py`, existing `test_auth.py` and `test_security.py`, and migration directory (001–029).
- **Kickoff documentation commit:** `6988d0e7d51b0b7842828cdd07947cf3f0dff5c9`.
- **Next implementation slice:** persistent server-side sessions with immediate revocation, fail-closed validation, and migration/integration tests. Then account state, recovery, MFA and permission matrix.
- **Qualification:** not yet run for PH-12 implementation; no PH-12 feature completion is claimed.


#### PH-12 execution update — customer account state
- Implemented migration 031 for active/suspended/closed customer account state and immutable transition history.
- Added operator-only account-state API, login enforcement, per-request persistent-session enforcement, same-transaction session revocation and audit evidence.
- Reactivation requires a fresh login; closed accounts cannot be reopened through this API.
- PostgreSQL integration test covers suspension, old-session rejection, blocked login, audit attribution, reactivation and fresh login.
- Operator identities remain deployment-managed bootstrap credentials; persistent operator identity lifecycle is still an open PH-12 requirement.
- PH-12 remains IN PROGRESS pending CI qualification and the remaining password-reset, MFA, permissions and operational controls.


#### PH-12 qualification update — customer account state
- GitHub Actions run [#371](https://github.com/purple-idiot/Picho/actions/runs/51767779620), commit `899cf60f9b543044c260cb51756fbaafcf985ed3`: all four jobs passed.
- Migration 031 applied and reran idempotently with checksum validation.
- PostgreSQL tests passed for immediate session invalidation on suspension, blocked subsequent login, audit attribution, reactivation requiring fresh login, and terminal account closure.
- API permission tests, control-plane suite, Chromium acceptance, SDK import and Compose/mail validation passed.
- This qualifies the customer account-state slice only. PH-12 remains IN PROGRESS; password recovery, MFA, operator identity lifecycle, complete permissions matrix and security runbook are outstanding.


#### PH-12 execution update — customer password recovery
- Added migration 032 and one-time, hashed, 30-minute reset tokens for verified active customer accounts.
- Reset request responses do not disclose account existence; rate limits cover IP, email and IP/email pair.
- Reset links carry the secret only in the URL fragment; the reset form submits it in a POST body.
- Successful reset changes the password, consumes all outstanding reset tokens and revokes all customer sessions atomically.
- SMTP delivery failure is logged without sensitive identifiers and does not alter the generic public response.
- Qualification pending CI. PH-12 remains IN PROGRESS.


#### PH-12 qualification update — customer password recovery
- GitHub Actions run [#374](https://github.com/purple-idiot/Picho/actions/runs/51769430932), commit `cea7a3f371c064b122ab697fe31dcc8a988e87b8`: all four jobs passed.
- Migration 032 applied and reran idempotently with checksum validation.
- PostgreSQL integration tests passed for expired-token rejection and successful reset, single-use consumption, password replacement and immediate session revocation.
- The control-plane suite passed 269 tests; password-reset API, email-fragment and rate-limit tests passed. Chromium acceptance, SDK import and Compose/mail validation passed.
- Customer password-recovery slice is qualified. PH-12 remains IN PROGRESS; MFA, operator identity lifecycle, full permission matrix, session inventory UX and security runbook remain open.


#### PH-12 execution update — multi-factor authentication
- Added migration 033 for per-identity TOTP configuration, encrypted secret storage, recovery codes, audit events and one-use login challenge nonces.
- Added RFC 6238 TOTP, replay prevention, one-time recovery codes, password reauthentication for enrollment/disable and MFA-required login for customer and bootstrap-operator identities.
- Added Security page and second-factor challenge UI for both account roles.
- Added separate `PICHO_MFA_ENCRYPTION_SECRET` to deployment configuration. Operators must preserve and back up this key; loss of the key makes enrolled TOTP secrets unrecoverable.
- PostgreSQL integration tests cover customer and operator MFA lifecycles, recovery and replay prevention. Qualification pending CI.
- PH-12 remains IN PROGRESS; the break-glass recovery runbook, persistent operator identity lifecycle, full permission matrix and session inventory UX remain open.


#### PH-12 qualification update — multi-factor authentication
- GitHub Actions run [#377](https://github.com/purple-idiot/Picho/actions/runs/51771529518), commit `e215c37e8275d1d8723a5db80fe5fb740b13a6b4`: all four jobs passed.
- Migration 033 applied and passed checksum/idempotency validation.
- Both PostgreSQL MFA lifecycle tests passed for customer and bootstrap operator, including enrollment, encrypted TOTP secret storage, one-use challenge nonce, TOTP replay rejection, recovery-code one-time use, disable and session revocation.
- All 284 control-plane unit tests passed (23 PostgreSQL-only tests were skipped in the unit job and run in the dedicated integration job). Chromium acceptance, SDK import and Compose validation passed.
- MFA slice is qualified. PH-12 remains IN PROGRESS for persistent operator identity lifecycle, complete permission matrix, session inventory UX, break-glass recovery and security runbook.


#### PH-12 execution update — session inventory
- Added migration 034 for a public UUID per new session and bounded user-agent metadata; legacy session rows remain valid.
- Added an authenticated session inventory API and Security-page session list, including current-device identification, individual revocation and sign-out-all.
- Session hashes remain private; no IP address is collected. Older rows without a public UUID are marked legacy and can be cleared with sign-out-all.
- PostgreSQL and Chromium acceptance coverage added. Qualification pending CI.
- PH-12 remains IN PROGRESS; operator identity lifecycle, complete permission matrix, break-glass recovery and security runbook remain open.


#### PH-12 qualification update — session inventory
- GitHub Actions run [#379](https://github.com/purple-idiot/Picho/actions/runs/51772293545), commit `c3f688b544a5372de9223f97cba8c50263833027`: all four jobs passed.
- Migration 034 applied and passed checksum/idempotency validation.
- PostgreSQL tests passed for current-session identification, legacy-session handling, individual revocation and refreshed inventory.
- All 286 control-plane unit tests passed (25 PostgreSQL-only tests were skipped in the unit job and executed in the dedicated integration job). Chromium acceptance, SDK import and Compose validation passed.
- Session inventory slice is qualified. PH-12 remains IN PROGRESS for persistent operator identity lifecycle, complete permission matrix, break-glass recovery and security runbook.
