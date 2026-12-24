# PH-03 — Picho Product Interfaces and Deployment Platform

## Product direction

Picho Hosting is an AI-native, programmable hosting platform. It is not limited to conventional shared hosting or a traditional hosting control panel.

Picho exposes one hosting control plane through three first-class interfaces:

1. **Picho Web Console** — visual website builder, customer hosting panel, and platform operator administration.
2. **Picho CLI** — terminal workflow for project initialization, build, preview, deploy, status, logs, domain verification, SSL status, and rollback.
3. **Picho SDK/API** — stable programmatic interface for Purple Idiot AI and independent developers or authorised third-party agents.

All interfaces must call the same versioned control-plane API and enforce the same identity, tenant authorization, policy, audit, and deployment rules. No interface may bypass the control plane or directly manipulate production Docker hosts.

## Product experiences

### Web Console

The web product has two distinct roles and surfaces:

- **Picho Admin**: platform operators manage customers, plans, nodes, service health, deployments, incidents, and audit events.
- **Picho Panel**: customers manage their websites, domains, deployments, usage, logs, and account settings.
- **Website Builder**: visual page and content editing with preview and publish workflows. It produces a versioned website artifact and submits it through the same deployment API used by the CLI and SDK.

The website builder is not a separate hosting backend. It is a project-authoring interface.

### CLI

Initial command surface (names are proposed and may be refined before implementation):

```bash
picho login
picho init
picho build
picho preview
picho deploy
picho deployments list
picho status
picho logs
picho rollback
picho domain verify
picho ssl status
```

CLI credentials must be revocable and scoped. Interactive login should use a secure device/browser flow where practical; CI and agent use should rely on explicitly provisioned service credentials with narrow scopes and expiry. Secrets must not be written into project files or printed in logs.

### Python SDK

The intended developer experience is:

```python
from idiot import picho

website = picho.site("my-business")
website.pages = ["index", "about", "services", "contact"]
website.config(framework="static", responsive=True)

deployment = picho.deploy(
    website=website,
    domain="www.example.com",
)

print(deployment.url)
print(deployment.status)
```

This is a target API example, not an implemented interface. The SDK should wrap the public Picho API; the `idiot.picho` namespace is the Purple Idiot integration adapter and should not be a requirement for independent Picho customers.

Domain and DNS operations are separate, explicit workflows. Picho may provide authoritative nameservers only after an authoritative DNS service is operated and secured. Otherwise, Picho must present the required records for the customer's existing DNS provider. Domain ownership verification is required before attaching a domain. SSL issuance follows successful domain validation and routing checks.

## Target architecture

```text
Picho Web Console ─┐
Picho CLI ─────────┼──> Versioned Picho Control Plane API
Picho SDK / Agents ┘              │
                                  ├── Identity, tenant and RBAC
                                  ├── Projects and deployment records
                                  ├── Domain and DNS lifecycle
                                  ├── Plans, quotas and billing boundary
                                  ├── Audit and policy checks
                                  └── Job queue / deployment orchestration
                                              │
                                      Isolated worker tier
                                              │
                                   Hosting nodes / runtime
                                              │
                                   Nginx, TLS, monitoring
```

The control-plane API records and authorizes intent. A separately isolated worker executes approved deployment jobs. The API process must never receive unrestricted Docker socket access. Workers must use narrowly scoped credentials and enforce resource, network, filesystem, and tenant isolation.

## Deployment lifecycle

A deployment should move through explicit, auditable states:

- `draft`
- `validated`
- `queued`
- `building`
- `ready_to_publish`
- `publishing`
- `active`
- `failed`
- `rolled_back`

The exact state model will be finalized with the deployment engine. Every deployment must be tied to a customer, project/site, immutable artifact digest, requested domain mapping, initiating principal, and audit trail. Repeated requests need idempotency protection. Rollback must select a previously verified artifact rather than rebuild from mutable source.

## Security and operational requirements

- One authorization and policy path for UI, CLI, SDK, and agent calls.
- Customer scope derived from authenticated membership, never trusted from a client-supplied customer ID alone.
- Service credentials scoped by customer, project, environment, and action; expiry and revocation supported.
- Human approvals for sensitive actions such as production domain changes, destructive operations, and plan upgrades where policy requires.
- Upload/build inputs treated as untrusted; enforce size, type, dependency, and resource limits.
- Build and runtime workloads isolated from the control plane and from other tenants.
- No production host Docker socket mounted into the API or customer workloads.
- DNS ownership checks, safe domain attachment, TLS automation, and renewal monitoring.
- Immutable deployment artifacts, audit events, logs with secret redaction, health checks, and rollback.
- Rate limits, abuse controls, quotas, backups, incident procedures, and billing enforcement before general availability.

## Delivery sequence

1. **PH-01 — VPS foundation:** complete.
2. **PH-02 — Control-plane foundations:** schema, authentication, and database-backed authorization foundations implemented; verify CI and continue security hardening.
3. **PH-03 — Deployment API and domain model:** define projects/sites, artifacts, deployment records, idempotent job submission, domain verification, and deployment status contracts. Keep execution disabled until worker isolation is implemented.
4. **PH-04 — Isolated deployment engine:** artifact upload, isolated static archive validation, immutable static publication, verified-domain HTTP routing and rollback requests are implemented on the feature branch. Arbitrary customer code execution, server-side build commands, dynamic runtime provisioning and TLS automation remain gated.
5. **PH-05 — CLI and Python SDK:** build both against the stable public API; add agent-scoped credentials.
6. **PH-06 — Customer Panel and Website Builder:** website/project management, visual editing, previews, publish flow, domains and logs.
7. **PH-07 — Picho Admin:** operator dashboard for customers, plans, nodes, deployments, health, audit and support operations.
8. **PH-08 — Production readiness:** DNS/TLS automation, quotas, billing, backups, monitoring, security review, incident response and controlled VPS rollout.

The interfaces may be developed in parallel once the API contract stabilizes. This sequence is a dependency order, not a requirement to finish every UI before SDK work.

## PH-03 implementation status

Implemented on the feature branch:

- Customer-scoped site/project creation and listing, with writer-role enforcement.
- Customer-scoped domain inventory and deployment detail/status lookup endpoints.
- Domain registration against an active hosting service.
- DNS TXT ownership challenge generation; only a SHA-256 token hash is stored.
- DNS TXT verification with challenge expiry.
- Deployment request records tied to customer, site, optional verified domain, immutable SHA-256 artifact digest, and artifact size.
- Customer-scoped idempotency keys and request fingerprints; reuse with a different payload is rejected.
- Deployment listing by customer and optional site.
- Site, domain, verification and deployment-request mutations write audit events in the same database transaction.
- Validated static deployment requests are queued for the isolated publisher; arbitrary customer code is never executed.
- Deployment history includes publication action and rollback target metadata.
- A writer-role-only rollback endpoint creates a new idempotent rollback operation for a previously published release.
- Verified domains attached to successful deployments receive host-specific routes through publisher-managed symlinks; Nginx serves the active release over HTTP.
- Per-site durable publication leases prevent concurrent releases from racing on the same site.
- PostgreSQL migration and HTTP/schema contract tests cover rollback and publisher lease fields.

## PH-04 implementation status

Implemented on the feature branch:

- Authenticated, customer-scoped artifact upload endpoint.
- Uploads are streamed with a 100 MiB limit and SHA-256 digest calculation.
- Artifacts are stored under a tenant-specific storage key on a persistent Docker volume.
- Deployment requests must reference an uploaded artifact with a matching digest and size.
- A separate non-root artifact worker runs on the private data network, with a read-only artifact mount, no Docker socket, no external network route, and CPU/memory/process limits.
- The worker checks archive integrity, digest, size, path traversal, symlinks, encrypted entries, file count, per-file size, total unpacked size and compression ratio.
- Only static ZIP archives containing a root `index.html` pass validation.
- The worker updates artifact and deployment validation states; rejected artifacts fail linked pending deployments.
- CI includes worker security tests, API contract tests, schema tests and Python compilation.

The validation worker does not extract or execute customer content. A separate non-root publisher rechecks the artifact digest and size, safely extracts static files into an immutable deployment directory, then atomically switches the site's `current` symlink. Rollback switches that pointer to a previously published immutable release and records a new deployment event. Verified domain names are mapped to the same active pointer, and Nginx reads the release volume read-only. Per-site database leases serialize publisher jobs. The publisher never runs npm, pip, shell scripts or arbitrary build commands. Customer runtime containers are not created.


## PH-04.3 implementation status

Implemented on the feature branch; CI passed at commit `3437f11c9b38a1d0198f00838dc0b3784d2171e0` (run [50667419593](https://github.com/purple-idiot/Picho/actions/runs/50667419593)):

- Added a tenant-scoped rollback endpoint: `POST /api/v1/customers/{customer_id}/deployments/{deployment_id}/rollback`.
- Rollback requires an authenticated customer writer and an idempotency key. It can target only a previously published, non-active release belonging to the same customer and site.
- A rollback creates a new deployment record with `publication_action='rollback'` and an immutable reference to the original release. Repeated rollback operations resolve to the original physical release directory.
- The publisher atomically switches the site's `current` pointer to the selected existing release; no release files are modified or deleted.
- The previous active deployment is marked `rolled_back`; the new rollback operation becomes the active deployment event.
- Verified domains attached to the deployment are mapped to the site's `current` pointer under the release volume. Nginx routes matching HTTP Host headers to those verified-domain roots; unknown hosts fall back to the control-plane API.
- Per-site durable publisher leases serialize deployment jobs and recover after a stale lease timeout.
- TLS issuance, renewal, HTTPS redirect policy, DNS provider integration, and production domain cutover are not implemented.

## Current scope boundary

The current implementation provides an initial Picho Admin and Customer Panel web console on the feature branch. Admin supports platform overview, customer inventory and operator-led customer provisioning. The customer panel supports workspace discovery, site creation, static ZIP upload and deployment requests, domain registration and DNS verification, deployment history and retry. The console is not yet a visual website builder. Arbitrary customer workload execution, server-side builds, authoritative DNS hosting, billing, CLI and Python SDK remain unimplemented. Production customer-domain TLS, browser-level end-to-end acceptance, accessibility/security review and production rollout remain outstanding. The SDK example and CLI command list above are product targets, not claims of existing functionality.
