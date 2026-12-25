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
