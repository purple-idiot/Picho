# Picho

Picho is the web-hosting and business-email brand being developed by Purple Idiot Technologies. The initial product is Picho Hosting; business email is a later milestone.

## Repository workflow

- Picho feature branches contain active development.
- Accepted changes merge into Picho main after review and CI.
- Production deployment must be triggered only from approved Picho main releases.
- This repository is independent of the Purple Idiot platform repository.

## PH-01 and PH-02 status

PH-01 establishes a repeatable single-VPS foundation with FastAPI, PostgreSQL, Nginx and Docker Compose.

PH-02 adds the initial multi-tenant control-plane schema, versioned database migrations, password-hashing and access-token primitives, and PostgreSQL-backed CI tests. HTTP authentication routes, role enforcement, dashboards and provisioning are not yet enabled.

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

\`\`\`bash
docker compose exec api python -m app.bootstrap_admin
\`\`\`

Verify:

```bash
curl --fail http://127.0.0.1:8080/health/live
curl --fail http://127.0.0.1:8080/health/ready
```

Persistent PostgreSQL data is kept in the named picho_pgdata volume. Do not use docker compose down -v where data must be retained.

## Security boundaries

- The HTTP listener binds to loopback by default.
- PostgreSQL is on a private Docker network and has no published host port.
- Never mount the Docker socket into the API.
- Customer resources must be scoped by authenticated membership, not by an untrusted customer ID supplied in a request.
- Provisioning will be handled by a separately isolated and narrowly permissioned worker, not by the API process.
- Do not expose the API publicly until Cloudflare Tunnel, origin policy and authentication routes have been reviewed.

## Hosting modes

- Shared: customer workloads have distinct identities and resource limits; shared does not mean sharing writable filesystems or process namespaces.
- Dedicated: isolation level (container, VM or dedicated VPS) must be explicit in the plan and enforced by the provisioner.

Neither customer workload mode is enabled yet.
