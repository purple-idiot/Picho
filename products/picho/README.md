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
- **PH-04:** tenant-scoped artifact uploads, SHA-256 integrity checks, isolated static ZIP validation, and a separate non-root static publisher implemented. Validated archives are extracted into immutable per-deployment release directories and activated through an atomic per-site `current` symlink. Nginx serves the published static files from a read-only release volume. Arbitrary customer code execution, server-side builds, custom-domain routing, TLS automation, and rollback controls remain disabled.

PH-04.2 adds a static publication queue, isolated publisher container, immutable release directories, and an atomic active-release pointer. Static previews are exposed at `/published/{customer_uuid}/{site_uuid}/current/` on the configured Nginx origin. This path is a staging interface, not a custom-domain or TLS-ready public hosting endpoint. CI passed at commit `99b163b1b88321bc691d611f81fa4581c368053c` (run [50654060677](https://github.com/purple-idiot/Picho/actions/runs/50654060677)): control-plane/schema tests, artifact and publisher security tests, Python compilation, publisher image build, and Compose validation passed.

## Quick start

Requirements: Ubuntu Server 24.04 LTS, Docker Engine and the Docker Compose plugin.

From the repository root:

```bash
cd products/picho/deploy
cp .env.example .env
```

Replace both placeholders in .env with long random secrets. Do not commit .env.

Start the stack:

```bash
docker compose up -d --build
docker compose ps
```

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
