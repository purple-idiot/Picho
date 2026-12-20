# Picho

Picho is the web-hosting and business-email brand being developed by Purple Idiot Technologies.

The initial product is **Picho Hosting**. Business email is a later product milestone and is intentionally not part of PH-01.

## PH-01 status

PH-01 establishes a secure, repeatable VPS deployment foundation:

- FastAPI control-plane skeleton with liveness and database-readiness endpoints.
- PostgreSQL service on a private Docker network.
- Nginx reverse proxy.
- Docker Compose deployment for a single VPS.
- Non-root, read-only control-plane container.
- Loopback-only HTTP binding for the initial environment.
- Separate CI validation for the Picho service and Compose configuration.

This is an infrastructure foundation, not yet a customer-ready hosting service. It does not provision customer sites, execute customer workloads, manage domains, issue production certificates, or provide mailbox hosting.

## Quick start

Requirements:

- Ubuntu Server 24.04 LTS (recommended VPS baseline).
- Docker Engine and the Docker Compose plugin.
- A non-root operator account with permission to run Docker.

From the repository root:

```bash
cd products/picho/deploy
cp .env.example .env
```

Edit `.env` and replace `POSTGRES_PASSWORD` with a long random secret. Do not commit `.env`.

Start the environment:

```bash
docker compose up -d --build
docker compose ps
```

Verify the local health endpoint:

```bash
curl --fail http://127.0.0.1:8080/health/live
curl --fail http://127.0.0.1:8080/health/ready
```

Stop the environment:

```bash
docker compose down
```

Persistent PostgreSQL data is kept in the named `picho_pgdata` volume. `docker compose down -v` deletes that volume and must not be used where data needs to be retained.

## Deployment boundary

The HTTP listener binds to `127.0.0.1` by default. Do not expose the control-plane API or database directly to the public internet. Cloudflare Tunnel, DNS automation, customer-domain routing and origin policy are planned for PH-02 after the VPS baseline is reviewed.

Never mount `/var/run/docker.sock` into the control-plane API. Future workload provisioning must be performed by a separately isolated, narrowly permissioned worker with explicit authorization and resource limits.

## Hosting modes

The product architecture supports two future service modes:

- **Shared:** customer sites run in separately identified and resource-limited workloads on shared host capacity. Shared does not mean sharing a writable filesystem or process namespace.
- **Dedicated:** a customer receives a separately allocated workload boundary and dedicated resource allocation. The exact isolation level (container, VM, or dedicated VPS) will be stated in the plan and enforced by the provisioner.

Neither customer workload mode is enabled by PH-01.
