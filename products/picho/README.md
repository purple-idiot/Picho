# Picho

Picho is the AI-native hosting platform by Purple Idiot Technologies. The initial product is Picho Hosting; business email is a later product.

## Product direction

Picho provides three first-class interfaces over one shared control plane:

- **Picho Web Console** — Picho Admin for operators, Picho Panel for customers, and a visual Website Builder.
- **Picho CLI** — project, build, preview, deployment, status, logs, domain, SSL and rollback workflows.
- **Picho SDK/API** — programmatic access for Purple Idiot AI, independent developers and authorised agents.

The interfaces share the same versioned API, identity, tenant authorization, policy checks and audit trail. See [PH-03 Product Interfaces and Deployment Architecture](PH-03-product-interfaces-and-deployment.md) for the target architecture and delivery sequence.

## Repository workflow

- Picho feature branches contain active development.
- Accepted changes merge into Picho main after review and CI.
- Production deployment must be triggered only from approved Picho main releases.
- This repository is independent of the Purple Idiot platform repository.

## Implementation status

- **PH-01:** repeatable single-VPS foundation with FastAPI, PostgreSQL, Nginx and Docker Compose.
- **PH-02:** multi-tenant schema, versioned migrations, Argon2id password hashing, JWT access tokens, login and identity endpoints, platform-admin authorization and tenant-membership checks. Customer provisioning remains disabled.
- **PH-03:** tenant-scoped site/project APIs, domain registration and DNS TXT verification, immutable deployment request records, idempotency, and deployment listing implemented.
- **PH-04:** tenant-scoped artifact uploads, SHA-256 integrity checks, isolated static ZIP validation, immutable static releases, atomic activation, verified-domain HTTP routing, and rollback requests through a separate non-root publisher. Arbitrary customer code execution, server-side builds, TLS automation, and customer runtime provisioning remain disabled.

PH-04.4 adds a pre-activation release-tree integrity gate for both new publications and rollback targets. The publisher rejects symlinks, non-regular files, empty or missing root `index.html`, unreadable trees, and releases exceeding the configured file-count or unpacked-size limits before swapping the active pointer. Dedicated publisher unit tests run in CI. This is a filesystem integrity gate, not an application-level HTTP health check. TLS issuance/renewal remains unimplemented and public production deployment remains disabled.

PH-04.2 added static publication through immutable per-deployment release directories and an atomic per-site active pointer. PH-04.3 adds a tenant-authorized rollback endpoint, durable per-site publisher leases, and Nginx HTTP routing for verified domains. Rollback creates a new auditable deployment operation that points to an existing immutable release; it does not rewrite or delete release files. Verified domains are mapped to the site's active pointer. Caddy now provides ACME-backed on-demand TLS for verified domains attached to an active published deployment. Its private authorization check requires an active customer, active hosting service, verified domain and active published deployment. Certificates and Caddy state persist in dedicated volumes. HTTP requests redirect to HTTPS. The Caddy edge replaces Nginx as the public static-site proxy. Server-side builds, arbitrary customer code execution, dynamic runtimes, and production VPS deployment remain out of scope. PH-04.3 CI passed at commit `3437f11c9b38a1d0198f00838dc0b3784d2171e0` (run [50667419593](https://github.com/purple-idiot/Picho/actions/runs/50667419593)): control-plane/schema tests, artifact/publisher security tests, Python compilation, publisher image build, Nginx configuration validation, and Compose validation passed.

## Quick start

Requirements: Ubuntu Server 24.04 LTS, Docker Engine and the Docker Compose plugin.

From the repository root:

```bash
cd products/picho/deploy
cp .env.example .env
```

Replace the database and JWT placeholders with long random secrets and set `ACME_EMAIL` to a monitored mailbox. Do not commit `.env`.

Start the stack (the example keeps both listeners on loopback):

```bash
docker compose up -d --build
docker compose ps
```

For public ACME issuance, first point each verified domain's A/AAAA records at this server, allow inbound TCP 80 and 443 (and optionally UDP 443 for HTTP/3), then set `PICHO_HTTP_BIND=0.0.0.0`, `PICHO_HTTP_PORT=80`, `PICHO_HTTPS_BIND=0.0.0.0`, and `PICHO_HTTPS_PORT=443`. Do not publish these listeners until the VPS firewall, origin access policy and control-plane security have been reviewed. Caddy obtains and renews certificates automatically only after a domain is DNS-verified and attached to an active published deployment; arbitrary hostnames are denied by the private authorization endpoint.

Compose starts PostgreSQL, runs pending schema migrations, then starts the API and Nginx. Create the first platform administrator interactively (the password is not passed on the command line):

```bash
docker compose exec api python -m app.bootstrap_admin
```

Verify:

```bash
curl --fail http://127.0.0.1:8080/health/live
curl --fail http://127.0.0.1:8080/health/ready
```

Persistent PostgreSQL data is kept in the named picho_pgdata volume. Do not use `docker compose down -v` where data must be retained.

## Security boundaries

- The HTTP listener binds to loopback by default.
- PostgreSQL is on a private Docker network and has no published host port.
- Never mount the Docker socket into the API.
- Customer resources must be scoped by authenticated membership, not by an untrusted customer ID supplied in a request.
- Provisioning will be handled by a separately isolated and narrowly permissioned worker, not by the API process.
- Do not expose the API publicly until the origin policy, authentication, and deployment security have been reviewed.

## Hosting modes

- **Shared:** customer workloads have distinct identities and resource limits; shared does not mean sharing writable filesystems or process namespaces.
- **Dedicated:** isolation level (container, VM or dedicated VPS) must be explicit in the plan and enforced by the provisioner.

Neither customer workload mode is enabled yet.
