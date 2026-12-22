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
- **PH-02:** multi-tenant schema, versioned migrations, Argon2id password hashing, JWT access tokens, login and identity endpoints, platform-admin authorization and tenant-membership checks. PH-06.2 adds platform-admin-only operator-led customer provisioning; public self-service signup remains disabled.
- **PH-03:** tenant-scoped site/project APIs, domain registration and DNS TXT verification, immutable deployment request records, idempotency, and deployment listing implemented.
- **PH-04:** tenant-scoped artifact uploads, SHA-256 integrity checks, isolated static ZIP validation, immutable static releases, atomic activation, verified-domain static routing over Caddy HTTPS, ACME certificate issuance/renewal, and rollback requests through a separate non-root publisher. Arbitrary customer code execution, server-side builds, and customer runtime provisioning remain disabled. PH-04.8 adds a tenant-scoped site deployment status/history API with current and last successful release snapshots, bounded recent history, failure counts and rollback counts. PH-04.9 adds writer-only cancellation of deployments that have not started publishing and retry as a new immutable deployment attempt linked to its failed source.

PH-04.4 adds a pre-activation release-tree integrity gate for both new publications and rollback targets. The publisher rejects symlinks, non-regular files, empty or missing root `index.html`, unreadable trees, and releases exceeding configured file-count or unpacked-size limits before swapping the active pointer. Dedicated publisher unit tests run in CI. This is a filesystem integrity gate, not an application-level HTTP health check.

PH-04.5 replaces the HTTP-only Nginx edge with Caddy and enables ACME on-demand TLS. The private authorization endpoint permits certificate issuance only for DNS-verified domains attached to an active deployment on an active site, customer and hosting service. Caddy automatically renews certificates and persists ACME state in dedicated volumes. HTTP requests redirect to HTTPS. The sample configuration deliberately keeps listeners on loopback; public ACME issuance requires correct DNS plus inbound TCP 80/443 and explicit public bind settings. No production VPS has been deployed.

PH-04.2 added immutable static releases and atomic activation. PH-04.3 added tenant-authorized rollback, durable per-site publisher leases and verified-domain HTTP routing. Rollback creates a new auditable deployment operation pointing to an existing immutable release. Arbitrary customer code execution, server-side builds, dynamic runtimes and customer runtime provisioning remain disabled.

PH-04.6 adds a post-activation HTTP smoke test in the isolated publisher. Before a deployment is marked active, the publisher serves the immutable release through a temporary loopback-only HTTP server and requires a successful response containing an HTML root page. If the probe fails, it atomically restores the previous `current` release pointer; if there was no previous release, it removes the failed pointer. The deployment is marked failed and its error is retained, while the prior active deployment remains active. This verifies static release HTTP delivery at the publisher boundary; it does not test public DNS, Caddy routing, ACME/TLS, browser behavior, external dependencies or application-specific business logic.

PH-04.7 adds durable deployment health telemetry. Each deployment now records whether the publisher's HTTP smoke test was healthy, failed or not run, along with the check timestamp, HTTP status, elapsed milliseconds and a concise error code. Tenant-scoped deployment list/detail APIs expose this information together with publication time and publication error, allowing the console and CLI to display a useful deployment history. These are deployment-time checks; continuous external uptime monitoring and customer-configurable health paths are not yet implemented.

PH-04.8 adds a tenant-authorized site deployment status endpoint at `GET /api/v1/customers/{customer_id}/sites/{site_id}/deployment-status`. It returns the site identity/status, current active deployment, most recent successful deployment with a healthy publisher check, bounded recent deployment and rollback history, and counts of failed and rollback operations in the returned window. The optional `limit` query parameter defaults to 20 and is constrained to 1–100. Site lookup and deployment history are both scoped by the authenticated customer and site; customer members may read the status, while write permissions remain required for deployment and rollback operations. This is an API operational view, not a customer web console or continuous uptime monitor.

- **PH-05.1:** host-side PostgreSQL backup, SHA-256/archive verification and guarded restore scripts. Backup retention and operational limitations are documented in [Picho Operations](deploy/OPERATIONS.md). This is database-only protection; artifact/release/Caddy volumes, off-host replication, scheduled backups and a full-platform recovery drill remain outstanding.
- **PH-05.2:** encrypted Restic off-site snapshots covering PostgreSQL, artifacts, published releases and Caddy state; guarded full-volume restore; systemd daily backup timer. A live remote repository and full restore drill are still required before disaster recovery can be accepted.
- **PH-06.1:** private-beta host preflight and public customer-domain smoke-test scripts, with CI safety checks. The release gates and current no-go decision are documented in [PH-06 Private Beta Readiness](PH-06-private-beta-readiness.md). These checks are tooling only; no production host or customer domain has passed them yet.
- **PH-06.2:** platform-admin-only operator-led customer provisioning creates an active customer, owner membership and shared static-hosting service atomically, with Argon2id password hashing and an audit event. Existing owner accounts are not reset; initial credentials require secure out-of-band delivery. Dedicated plans and public self-service signup remain disabled. Live production operator access is not yet configured.
- **PH-06.4 / PH-07 foundation:** initial Picho Web Console is implemented on the feature branch. `/admin` provides platform overview, customer inventory and operator-led customer provisioning; `/panel` provides customer workspace discovery, website creation, ZIP upload/deployment requests, domain registration and verification, deployment history and retry. The console is a first usable management interface, not a visual website builder. Browser-level end-to-end testing, UI accessibility/security review, customer-facing TLS/domain acceptance and production rollout remain outstanding.\n- **PH-06.3:** a read-only Ubuntu 24.04 host security/capacity audit checks Docker, UFW inbound defaults, SSH policy, NTP, disk/memory headroom and wildcard API/database listeners. CI checks its shell syntax and CLI safety. Live VPS, provider firewall, DNS and ACME evidence are still pending.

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

Compose starts PostgreSQL, runs pending schema migrations, then starts the API and Caddy. Create the first platform administrator interactively (the password is not passed on the command line):

```bash
docker compose exec api python -m app.bootstrap_admin
```

Verify:

```bash
docker compose exec api python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/live')"
docker compose exec api python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/ready')"
```

Persistent PostgreSQL data is kept in the named picho_pgdata volume. Do not use `docker compose down -v` where data must be retained.

## Security boundaries

- The HTTP listener binds to loopback by default.
- PostgreSQL is on a private Docker network and has no published host port.
- Never mount the Docker socket into the API.
- Customer resources must be scoped by authenticated membership, not by an untrusted customer ID supplied in a request.
- Customer provisioning is restricted to the platform-admin-only operator endpoint; do not expose that endpoint publicly without an approved operator access design.
- Do not expose the API publicly until the origin policy, authentication, and deployment security have been reviewed.

## Hosting modes

- **Shared:** customer workloads have distinct identities and resource limits; shared does not mean sharing writable filesystems or process namespaces.
- **Dedicated:** isolation level (container, VM or dedicated VPS) must be explicit in the plan and enforced by the provisioner.

The initial shared static-site service can be provisioned, but arbitrary customer runtimes and dedicated workload provisioning are not enabled.


PH-04.9 adds `POST /api/v1/customers/{customer_id}/deployments/{deployment_id}/cancel` and `POST /api/v1/customers/{customer_id}/deployments/{deployment_id}/retry`. Cancellation is allowed only while an operation remains in a pre-publication state; publisher-claimed operations cannot be cancelled. Retry is restricted to failed operations on active sites with a validated artifact and, when applicable, a still-verified domain. A retry creates a new deployment record with a new idempotency key and immutable `retry_of_deployment_id` lineage; rollback retries preserve the original immutable release target. Both actions require a customer writer role and emit audit events. The platform capability endpoint advertises both controls. This does not yet provide a browser console or a live production operations environment.
