# PH-12 — Identity, Access and Security Lifecycle

**Repository:** `purple-idiot/Picho`  
**Execution branch:** `feature/picho-hosting`  
**Status:** IN PROGRESS  
**Predecessor:** PH-11 PASS at `4140a3d03bb89c6cb8b96c60118f2a0b00c0dfb7`

## Objective

Complete the persistent identity, session, account-state and security lifecycle for customer and operator identities. Existing short-lived signed bearer tokens and login rate limits are foundations, not completion of this milestone.

## Initial repository audit

Inspected on 2026-12-25 at branch HEAD `4140a3d03bb89c6cb8b96c60118f2a0b00c0dfb7`:

- `products/picho/control-plane/app/auth.py`: signed one-hour bearer tokens; bootstrap operator credentials are environment-configured; token verification checks issuer, signature, expiry, role and customer email-verification claim. Tokens have no persistent session identifier or server-side revocation lookup.
- `products/picho/control-plane/app/customers.py`: customer password hashing and verification, customer registration and email verification exist. The inspected customer lookup does not enforce a persistent account active/suspended/closed state.
- `products/picho/control-plane/app/security.py`: PostgreSQL-backed login, registration and verification-resend rate limits exist. No session lifecycle, password-reset lifecycle or MFA lifecycle was found in the inspected module.
- `products/picho/control-plane/app/main.py`: current auth routes include bootstrap/customer token issuance and identity lookup; no logout/revoke/session-management or MFA/password-reset lifecycle routes were found in the route scan.
- Existing auth/security tests cover bearer-token validation and rate-limit key properties. Existing migrations end at 029; no persistent session, password-reset or MFA migration was present in the migration directory listing.
- PH-11 is closed. This work must not regress its tenant isolation, customer email verification, publication lifecycle or audit behaviour.

## Gap matrix

| Requirement | Existing evidence | PH-12 work required |
|---|---|---|
| Persistent sessions | Stateless signed bearer tokens | Persist session IDs/digests, expiry, creation/last-use metadata and revocation; validate every authenticated request against session state |
| Logout and revocation | No logout/revoke route found | Logout current session; revoke one/all sessions; enforce immediate invalidation |
| Account state | Customer records and tenant membership exist | Add explicit active/suspended/closed enforcement at login and authorization boundaries; define operator account lifecycle |
| Password recovery | No reset workflow found | Hashed, short-lived, single-use reset tokens; anti-enumeration responses; rate limits and notification; replay/expiry tests |
| MFA | No MFA lifecycle found; capability response reports MFA not enabled | Operator MFA minimum, customer MFA support, recovery codes and audited factor reset |
| Roles/permissions | Customer/operator role distinction and tenant membership role exist | Explicit permission matrix; least privilege; prevent role escalation and cross-tenant access |
| Secret/session rotation | Signing secret from environment | Document rotation, revoke/invalidate semantics and operational procedure |
| Security audit | Some resource and mail audit trails exist | Auditable authentication, session, recovery, MFA and privileged account events |

## Implementation sequence

1. Add persistent session storage and a migration with indexed session lookup, revocation and expiry fields. Use opaque random session identifiers in signed tokens; persist only a keyed digest. Fail closed if session persistence is unavailable.
2. Add current-session logout, individual session revocation and revoke-all-sessions APIs; test immediate invalidation and expiry.
3. Add customer/operator account state and enforce it on authentication and each request, including existing token sessions.
4. Add password reset request/consume flows with single-use hashed tokens, bounded expiry, anti-enumeration behaviour, rate limiting and notification integration.
5. Add operator MFA (TOTP plus hashed one-time recovery codes) and customer MFA support; require MFA for operator access according to the rollout policy. Audit enrollment, challenge, recovery and reset.
6. Define and test the role/permission matrix, tenant boundaries and security event audit trail.
7. Run migration upgrade/idempotency, unit, PostgreSQL integration, API, browser, security and full CI checks. Update the master plan with commit and job-level evidence.

## Acceptance gates

- Session expiry, logout, individual revocation and global revocation are enforced on every protected request.
- Database/session-store failures fail closed; tokens cannot bypass revocation by replay.
- Suspended/closed accounts cannot authenticate or continue using previously issued sessions.
- Password reset tokens are hashed at rest, single-use, expire, are rate-limited and do not disclose whether an email exists.
- MFA enrollment/challenge/recovery is tested, recovery codes are single-use, and operator MFA cannot be bypassed by an alternate route.
- Permission tests cover customer, tenant owner/member, support operator and platform administrator boundaries, including cross-tenant and privilege-escalation attempts.
- Sensitive security events are auditable without storing passwords, raw tokens, MFA secrets or recovery codes.
- Fresh-install and upgrade migrations, API tests, PostgreSQL integration tests, browser acceptance and Compose validation pass.
- Threat model and security runbook document session revocation, recovery, MFA and secret rotation.
- No open critical/high security or data-loss finding remains.

## Execution rules

- Work only on `feature/picho-hosting`; never modify or merge into `main`.
- Do not weaken existing customer email verification or PH-11 lifecycle protections.
- Do not mark PH-12 PASS until every acceptance gate is evidenced by CI and documented review.


## Execution log — 2026-12-25

### Slice 1 — Persistent sessions and revocation

**Implementation pushed to `feature/picho-hosting`:**
- Migration `030_persistent_auth_sessions.sql` creates durable server-side session records. Only a keyed HMAC digest of the opaque session UUID is stored; raw session IDs are carried only in signed bearer tokens.
- `app/sessions.py` implements session creation, identity/tenant-bound validation, current-session revocation and revoke-all. Session-store failures fail closed with HTTP 503; missing, expired, revoked or mismatched sessions are rejected.
- `app/auth.py` now requires a valid persistent session on every authenticated request. Legacy stateless tokens without a session ID are rejected.
- Operator and verified-customer login now persist a session before returning a token.
- APIs added: `POST /api/v1/auth/logout`, `DELETE /api/v1/auth/sessions/{session_id}` (same-identity only), and `POST /api/v1/auth/logout-all`.
- Added PostgreSQL integration tests for immediate revocation, revoke-all and fail-closed store errors. Added unit API tests for logout endpoints and adjusted isolated tests to mock the session validation boundary.
- Migration CI assertion increased from 29 to 30, and the PostgreSQL integration workflow now includes `test_sessions_db.py`.

**Commits:** migration `f3fd212f195d2c7c4be90ecc7fbf5e3a3a43c7d5`; session service `676854c22dbe88ddc0605816eeed2e8c866dc353`; auth enforcement `f232b37519f3219a501bde0a69918fd8642a0fae`; token session binding `b60df10731ca4ae989c3075d65d43b2d571620d9`; login/logout wiring and tests are in subsequent branch commits.

**Slice 1 status note:** this was the initial persistent-session implementation checkpoint. The subsequent slice sections below record later delivery and qualification; use those sections for current PH-12 status.


### Slice 2 — Customer account state and session invalidation

**Implementation pushed to `feature/picho-hosting`:**
- Migration `031_customer_account_lifecycle.sql` adds explicit `active`, `suspended` and terminal `closed` states, transition timestamps and a durable operator-reason audit table.
- Customer authentication returns account state and blocks login for suspended or closed accounts after valid credentials are proven.
- Persistent session validation checks that a customer is still active and still has membership in the session tenant. This check runs on every authenticated request; it does not rely only on the suspension endpoint's revocation update.
- Operator-only API `PATCH /api/v1/admin/customers/{customer_id}/status` supports suspend, reactivate and close transitions. Suspension and closure revoke all active customer sessions in the same database transaction as the state change and audit event.
- Reactivation does not restore previously revoked sessions; the customer must authenticate again. Closed accounts are terminal.
- Admin customer listing now includes account state and last state-change timestamp.
- Added API permission/validation tests and PostgreSQL lifecycle integration coverage for suspension, immediate session invalidation, blocked login, audit history and reactivation.

**Scope boundary:** the operator identity remains the deployment-managed bootstrap credential configured through protected environment variables. Persistent operator account provisioning and lifecycle still need their own design and are not claimed complete by this slice.

**Qualification:** PASS for this slice on 2026-12-25. GitHub Actions run [#371](https://github.com/purple-idiot/Picho/actions/runs/51767779620) for commit `899cf60f9b543044c260cb51756fbaafcf985ed3` completed successfully with all four jobs passing: `provisioner-migration-validation`, `control-plane-tests`, `sdk-import` and `compose-validation`. Migration 031 applied and its second execution was skipped by checksum/idempotency validation. Both PostgreSQL account-state integration tests passed (suspension/revocation/reactivation and terminal closure). Chromium browser acceptance passed. Customer account-state slice is qualified; PH-12 remains IN PROGRESS.


**Account-state semantics:** account suspension/closure disables customer authentication and revokes sessions. It does not delete customer data or silently remove published website content, DNS records or mail resources. Resource/service suspension and retention must be handled through their own audited operational workflows and policy; account closure is not a destructive data purge.


### Slice 3 — Customer password recovery

**Implementation pushed to `feature/picho-hosting`:**
- Migration `032_customer_password_reset_tokens.sql` stores one-way SHA-256 token digests, 30-minute expiry and single-use consumption state.
- Reset requests are rate-limited by source IP, normalized email and IP/email pair. Responses are identical for known, unknown, unverified, suspended and closed accounts.
- Only verified, active customers receive reset tokens. New requests invalidate previous unused tokens.
- The reset link carries its token in the URL fragment, not the HTTP request URL. The reset page reads the fragment client-side and submits the token in a POST body; responses are non-cacheable.
- Password changes require 12–256 characters, consume all outstanding reset tokens and revoke all existing customer sessions in the same database transaction.
- SMTP failure is not reflected in the public response, avoiding a mail-configuration account-enumeration oracle. Failure is logged without the address or token.
- Customer sign-in UI includes a password-reset request form. PostgreSQL integration coverage exercises token hashing, expiry, single-use semantics, password replacement and session invalidation.

**Qualification:** PASS for the password-recovery slice on 2026-12-25. GitHub Actions run [#374](https://github.com/purple-idiot/Picho/actions/runs/51769430932) for commit `cea7a3f371c064b122ab697fe31dcc8a988e87b8` completed successfully with all four jobs passing. Migration 032 applied and reran idempotently. Both PostgreSQL integration tests passed: expired-token rejection and successful password change with single-use consumption and immediate session revocation. The 269-test control-plane suite passed, the reset email fragment handling and rate-limit tests passed, Chromium acceptance passed, and Compose/mail plus SDK validation passed. Password-recovery slice is qualified; PH-12 remains IN PROGRESS.


### Slice 4 — Multi-factor authentication

**Implementation pushed to `feature/picho-hosting`:**
- Migration `033_authenticator_mfa.sql` adds per-identity MFA state, recovery-code digests, security audit events and short-lived single-use login challenges.
- TOTP uses standard six-digit, 30-second RFC 6238 codes with a one-step clock-skew window. A persisted last-used time step prevents TOTP replay.
- TOTP secrets are encrypted at rest with Fernet; the encryption key is derived with HKDF from the separate `PICHO_MFA_ENCRYPTION_SECRET`. The key must be a different random secret of at least 32 bytes, kept stable and backed up. Losing it makes enrolled TOTP secrets unreadable; key rotation requires a controlled re-encryption process.
- Password login for both customer and bootstrap-operator identities now returns a five-minute MFA challenge instead of creating a session. The challenge nonce is stored as an HMAC digest and consumed exactly once together with successful TOTP or recovery-code verification.
- Enrollment and disable require current-password reauthentication. Enabling or disabling MFA revokes all existing sessions for that identity.
- Ten single-use recovery codes are generated at enrollment. Only HMAC digests are stored; plaintext codes are returned once and displayed once in the Security page.
- MFA challenge, enrollment confirmation and disable attempts are rate-limited by source IP and identity. MFA secrets and recovery-code responses use no-store headers.
- Customer and operator consoles include a Security page; login forms handle the second-factor challenge.
- PostgreSQL integration coverage exercises customer and bootstrap-operator enrollment, encrypted storage, TOTP challenge, replay rejection, recovery-code one-time use, disable and session revocation.

**Operational boundary:** if a user loses both their authenticator and every recovery code, self-service recovery is not available yet. The audited break-glass recovery procedure remains a PH-12 runbook item. Operator identities remain the deployment-managed bootstrap identity; a persistent operator identity lifecycle is still outstanding.

**Qualification:** PASS on 2026-12-25. GitHub Actions run [#377](https://github.com/purple-idiot/Picho/actions/runs/51771529518) for commit `e215c37e8275d1d8723a5db80fe5fb740b13a6b4` completed successfully with all four jobs passing. Migration 033 applied and reran idempotently. Both PostgreSQL MFA lifecycle tests passed for customer and bootstrap operator, including encrypted-secret storage, TOTP replay rejection, one-use challenge consumption, recovery-code one-time use, MFA disable and session revocation. The 284-test control-plane suite passed (23 database-only tests skipped there and executed in the PostgreSQL job); Chromium acceptance, SDK import and Compose validation passed. MFA slice is qualified; PH-12 remains IN PROGRESS.


### Slice 5 — Session inventory and per-session revocation

**Implementation pushed to `feature/picho-hosting`:**
- Migration `034_auth_session_inventory.sql` adds a public UUID session identifier and a bounded user-agent label to new session records. Existing rows remain supported as legacy sessions.
- `GET /api/v1/auth/sessions` lists active sessions in the authenticated workspace, identifies the current session by its HMAC digest, and never returns the stored session hash.
- Existing per-session revocation is surfaced in the Security page. Users can revoke another active session or sign out all sessions in the current workspace.
- The Security page displays browser/device user-agent, creation time, last activity and expiry. User-agent values are capped at 512 characters and escaped in the UI; IP addresses are not collected.
- Legacy sessions without a stored public UUID remain visible and can be cleared with the sign-out-all action, but cannot be individually revoked from the inventory.
- PostgreSQL integration coverage verifies current-session identification, legacy-session handling, individual revocation and session inventory updates.

**Qualification:** PASS on 2026-12-25. GitHub Actions run [#379](https://github.com/purple-idiot/Picho/actions/runs/51772293545) for commit `c3f688b544a5372de9223f97cba8c50263833027` completed successfully with all four jobs passing. Migration 034 applied and reran idempotently. PostgreSQL tests passed for current-session identification, legacy-session handling, individual session revocation and inventory refresh. The 286-test control-plane suite passed (25 PostgreSQL-only tests were skipped there and run in the integration job); Chromium acceptance, SDK import and Compose validation passed. Session inventory slice is qualified; PH-12 remains IN PROGRESS.
