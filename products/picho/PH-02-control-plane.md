# PH-02 — Picho Control Plane Foundations

## Objective
Establish the data and security foundations for Picho Admin (operator/WHM equivalent) and Picho Panel (customer/cPanel equivalent). This increment does not expose customer registration, billing actions, server provisioning, or workload execution.

## Implemented
- PostgreSQL schema and versioned migration runner.
- Customer, user, membership, plan, server-node, hosting-service, domain, and audit-event entities.
- Tenant-scoped roles: owner, admin, billing, developer, viewer.
- Composite foreign-key enforcement prevents a domain from being attached to another customer's hosting service.
- Argon2id password hashing through pwdlib.
- Interactive first-platform-admin bootstrap command; it reads the password without placing it in shell history.
- Short-lived HS256 access-token primitives with issuer, audience, expiry, not-before, and required claims.
- Fail-closed signing configuration; no built-in production secret.
- CI integration tests for migration idempotency and schema structure.

## Security boundaries
1. Every customer-owned resource must be queried with customer scope derived from authenticated membership, never an untrusted request field alone.
2. Customer roles never imply platform-admin privileges.
3. Passwords are stored only as Argon2id hashes.
4. Access tokens default to 15 minutes and cannot exceed 30 minutes in this implementation.
5. PICHO_JWT_SECRET must be supplied through deployment secrets and contain at least 32 bytes. Never commit it.
6. Provisioning is not performed by the API process. A future isolated worker receives narrowly scoped, audited jobs.
7. Audit events must not contain passwords, tokens, private keys, or provider credentials.

## Not yet implemented
- HTTP login/logout and refresh-token endpoints.
- Invitation and account recovery flows.
- Route-level RBAC enforcement.
- Admin and customer web interfaces.
- Billing, registrar and Cloudflare integrations.
- Server provisioning or customer workload execution.

These are subsequent PH-02/PH-03 increments and must be tested before customer exposure.
