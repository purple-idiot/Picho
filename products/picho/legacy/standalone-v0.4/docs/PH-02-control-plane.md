# PH-02 — Picho Control Plane Foundations

## Objective
Establish the data, authentication, and authorization foundations for Picho Admin (operator/WHM equivalent) and Picho Panel (customer/cPanel equivalent). This increment does not expose customer registration, billing actions, server provisioning, or workload execution.

## Implemented
- PostgreSQL schema and versioned migration runner.
- Customer, user, membership, plan, server-node, hosting-service, domain, and audit-event entities.
- Tenant-scoped roles: owner, admin, billing, developer, viewer.
- Composite foreign-key enforcement prevents a domain from being attached to another customer's hosting service.
- Argon2id password hashing through pwdlib.
- Interactive first-platform-admin bootstrap command.
- Short-lived HS256 access tokens with issuer, audience, expiry, not-before, and required claims.
- Email/password login and authenticated identity endpoint.
- Platform-admin-only overview endpoint; platform admin is checked against the database on every request.
- Customer context endpoint checks active membership in PostgreSQL on every request. Token role claims are not used as authorization evidence.
- Fail-closed signing configuration; no built-in production secret.

## Security boundaries
1. Every customer-owned resource must be queried with customer scope derived from authenticated membership, never an untrusted request field alone.
2. Customer roles never imply platform-admin privileges.
3. Platform-admin status and active-user status are reloaded from the database for authenticated requests.
4. Passwords are stored only as Argon2id hashes.
5. Access tokens default to 15 minutes and cannot exceed 30 minutes.
6. PICHO_JWT_SECRET must be supplied through deployment secrets and contain at least 32 bytes. Never commit it.
7. Provisioning is not performed by the API process. A future isolated worker receives narrowly scoped, audited jobs.
8. Audit events must not contain passwords, tokens, private keys, or provider credentials.

## Not yet implemented
- Refresh-token rotation, logout/revocation, password recovery, and MFA.
- Invitation and account recovery flows.
- Full permission matrix for every customer operation.
- Admin and customer web interfaces.
- Billing, registrar and Cloudflare integrations.
- Server provisioning or customer workload execution.

These controls must be completed and tested before customer exposure.
