# Picho Hosting — PH-01 Architecture

**Status:** Initial implementation baseline  
**Infrastructure decision:** VPS first  
**Hosting model:** Shared and dedicated, designed now; customer workload provisioning deferred  
**Parent:** Purple Idiot Technologies

## 1. Objective

Establish a secure and repeatable Linux VPS foundation on which Picho Hosting can be built. PH-01 provides the control-plane service shell, reverse proxy, database boundary, container deployment and health checks.

PH-01 is not a production hosting launch. It does not accept customer uploads, run customer code, create domains, issue customer certificates, or operate mailboxes.

## 2. Topology

```text
                       Internet
                          |
                 Cloudflare (later PH-02)
                          |
              Cloudflare Tunnel (later PH-02)
                          |
                  Nginx reverse proxy
                    127.0.0.1:8080
                          |
                 picho_edge network
                          |
                FastAPI control plane
                    /health/*
                    /api/v1/*
                          |
                 picho_data network
                          |
                     PostgreSQL
                 (no published port)
```

The initial Compose configuration binds Nginx to loopback only. This is intentional: PH-01 must not accidentally publish an unfinished control-plane API. PH-02 will add a Cloudflare Tunnel and explicit hostname routing after the VPS baseline is deployed and reviewed.

## 3. Components

| Component | Responsibility | PH-01 state |
|---|---|---|
| Ubuntu Server LTS | VPS host operating system | Deployment target |
| Docker Engine / Compose | Service packaging and lifecycle | Compose definition |
| Nginx | Single HTTP entry point and reverse proxy | Implemented |
| FastAPI | Picho control-plane service shell | Implemented |
| PostgreSQL | Private control-plane persistence foundation | Implemented |
| Cloudflare | DNS, edge protection and tunnel | PH-02 |
| Customer workload provisioner | Create and isolate customer sites | Later milestone |
| Mail platform | Business mailboxes and delivery | Later milestone |

## 4. Network and security boundaries

- Nginx is the only service with a published port, bound to loopback by default.
- PostgreSQL has no published host port and is attached only to the internal data network.
- The API joins the edge and data networks; Nginx joins only the edge network.
- The API container runs as a non-root UID, with a read-only root filesystem, dropped Linux capabilities and `no-new-privileges`.
- The database password is supplied through an untracked `.env` file. No real credentials belong in Git.
- Health endpoints expose service status only; they do not return credentials or database details.
- The API must never receive the Docker socket. Customer workload creation will use a separate provisioner boundary with scoped commands, policy checks, quotas and audit records.
- Customer workloads must not share writable volumes, credentials, or process namespaces across tenants.

## 5. Shared and dedicated hosting model

The control plane will eventually represent hosting plans separately from runtime placement:

- Shared plans allocate a site workload with CPU, memory, storage, process and bandwidth limits on a shared capacity pool.
- Dedicated plans allocate a separately isolated runtime boundary and an explicit resource reservation.
- Each site has an immutable tenant and site identity, a deployment revision, resource policy, domain bindings and lifecycle state.
- A future provisioner will reconcile desired state to actual workloads. API requests will not directly execute shell commands or Docker operations.

PH-01 intentionally does not implement those provisioning operations. This prevents a basic control-plane container from becoming a privileged remote-code-execution surface.

## 6. Cloudflare integration plan

PH-02 will introduce Cloudflare Tunnel as the preferred origin connection so the VPS does not need a publicly exposed management port. The integration will:

1. Read the tunnel token from a secret store or protected runtime environment.
2. Route approved hostnames to the Nginx entry point.
3. Keep DNS records and proxy state in a provider adapter.
4. Validate ownership before attaching a customer domain.
5. Keep mail-related DNS records DNS-only; SMTP and IMAP are not ordinary Cloudflare HTTP-proxied traffic.
6. Keep the control plane portable so a future Picho-owned data centre can replace the VPS origin.

## 7. Acceptance criteria

PH-01 is ready for review when:

- [ ] The control-plane image builds from the checked-in Dockerfile.
- [ ] The API starts without running as root.
- [ ] `GET /health/live` returns HTTP 200 without depending on PostgreSQL.
- [ ] `GET /health/ready` returns HTTP 200 only when PostgreSQL is reachable; otherwise HTTP 503.
- [ ] Nginx proxies health requests to the API.
- [ ] PostgreSQL has no published host port.
- [ ] Nginx binds to loopback by default.
- [ ] No credentials or Cloudflare tokens are committed.
- [ ] Compose configuration validation and service unit tests pass.
- [ ] No customer workload provisioning is enabled.

## 8. Explicitly out of scope

Customer account registration, billing, domain purchasing, DNS automation, Cloudflare API integration, customer website provisioning, PHP/Node/Python workload runtimes, automated customer SSL issuance, backup orchestration, mailbox hosting, public production exposure, multi-region scheduling and data-centre automation are not PH-01 deliverables.
