# PH-06: Private Beta Readiness

## Purpose

PH-06 is the release gate between feature-branch implementation and a controlled customer beta. Passing repository CI is necessary but is not production acceptance. No public signup, paid hosting commitment or general-purpose runtime hosting is authorized by this milestone.

## Current product boundary

The first beta is limited to static websites containing HTML, CSS, JavaScript and static assets uploaded as ZIP files. Customer-supplied server-side code is not executed. PHP, Node.js, Python runtimes, databases, mail hosting, build pipelines, automated billing and customer self-service provisioning are out of scope.

The control plane has authentication and tenant-scoped site, domain, artifact and deployment APIs, plus a platform-admin-only operator provisioning endpoint. It still has no customer web console or self-service signup. Beta onboarding must remain operator-led and must not be represented as self-service; do not create customers by ad-hoc production SQL.

## PH-06.2: operator-led customer provisioning

The platform-admin-only endpoint is:

`POST /api/v1/admin/customers/provision`

It creates, in one PostgreSQL transaction:
- a new active customer with a validated DNS-safe slug;
- a new owner user, or an owner membership for an existing active user (existing credentials are never reset);
- an active shared static-hosting service using an existing active shared hosting plan;
- a `customer.provision` audit event recording the operator and provisioned resource identifiers.

The endpoint rejects inactive or dedicated plans, inactive existing owner accounts and duplicate customer slugs. A new owner requires an initial password of at least 12 characters. The password is hashed using the existing Argon2id password hasher and is never returned in the API response or written to the audit event. The operator must deliver the initial password securely out of band. This endpoint does not send email, create a self-service signup, provision a dedicated server or activate arbitrary customer runtimes.

Example request:

```json
{
  "name": "Example Customer",
  "slug": "example-customer",
  "owner_email": "owner@example.org",
  "owner_display_name": "Example Owner",
  "owner_password": "a-long-random-initial-password",
  "hosting_plan_id": "UUID-OF-ACTIVE-SHARED-PLAN"
}
```

The response identifies the customer, owner account, hosting service and the operator-led onboarding requirement. Existing users can be attached by omitting `owner_password`; their current password is unchanged.

Only an authenticated platform administrator can call this endpoint. It is not exposed through the Caddy public edge in the current deployment design. Before production use, the platform-admin API access path must be deployed through an approved restricted operator access mechanism.

## PH-06.1: Host preflight and public-domain smoke tests

### Host preflight

From the deployed checkout:

```bash
cd /opt/picho/products/picho/deploy
sudo chmod 600 .env
sudo bash ./ops/preflight.sh
```

For a proposed public beta host, explicitly require public listener configuration:

```bash
sudo env PICHO_PREFLIGHT_REQUIRE_PUBLIC=YES bash ./ops/preflight.sh
```

The preflight checks the protected environment file, required host commands, non-placeholder database/JWT secrets, ACME contact email, optional public bind/port requirements, and Docker Compose configuration. It does not inspect cloud firewall rules, provider security groups, DNS delegation, the running application's behavior or external network reachability.

### Customer-domain smoke test

After a customer domain is verified and attached to an active published static site:

```bash
sudo bash ./ops/beta-smoke.sh customer.example
```

This checks HTTP-to-HTTPS redirection, publicly trusted TLS certificate validation, HTTPS response status and a non-empty HTML root page. It does not test application-specific functionality, browser compatibility, API access, performance or uptime over time.

## PH-06.3: Production infrastructure gate

Do not invite beta customers until every item below is evidenced on the actual VPS.

A read-only host security audit is available:

```bash
cd /opt/picho/products/picho/deploy
sudo bash ./ops/host-security-audit.sh
```

It checks Ubuntu 24.04, Docker/Compose availability, active UFW with default inbound deny, effective SSH key/password/root-login policy, NTP synchronization, free disk and memory, and absence of wildcard listeners on PostgreSQL (5432) and API (8000). It does not change host settings. Resolve every failure before public exposure. The audit cannot inspect provider firewalls/security groups, external DNS or public reachability; those require separate evidence.


- [ ] Ubuntu Server 24.04 host provisioned and patched.
- [ ] Docker Engine and Compose plugin installed from approved sources.
- [ ] Host SSH access restricted to named operators and key-based authentication.
- [ ] Firewall allows only required inbound services; PostgreSQL and the control-plane API are not directly internet-exposed.
- [ ] DNS A/AAAA records point to the production host; stale or unintended AAAA records are removed.
- [ ] Caddy is bound publicly only after firewall and origin access review.
- [ ] ACME certificate issuance and renewal path tested against a real domain.
- [ ] Host time synchronization, disk capacity, memory and CPU headroom verified.
- [ ] Secrets are stored outside Git with restrictive permissions and a documented rotation owner.
- [ ] Reboot test confirms Compose services recover without manual data repair.

## PH-06.4: Customer and security gate

- [ ] An audited operator-led customer, user, membership and hosting-service provisioning workflow exists.
- [ ] Customer-facing onboarding instructions and support contact are prepared.
- [ ] Tenant-isolation tests cover cross-customer site, artifact, domain, deployment and status access.
- [ ] Authentication abuse controls, rate limits and credential lifecycle gaps have an approved mitigation plan.
- [ ] Upload and publication limits are documented and tested under concurrent customer activity.
- [ ] Customer data handling, acceptable-use policy, privacy notice and service terms are reviewed.
- [ ] Incident response owner, escalation path and customer communication procedure are named.
- [ ] A tested process exists to suspend a customer or site safely.
- [ ] Customer API access is exposed only through an approved edge/authentication design; the current Caddy config does not publish the API.

## PH-06.5: Recovery and operations gate

- [ ] Restic repository is initialized on a separate off-host destination.
- [ ] Repository password and provider credentials are backed up separately and access-controlled.
- [ ] Automated backup timer is installed and a scheduled run is observed.
- [ ] Full-platform backup contains PostgreSQL, artifacts, releases and Caddy state.
- [ ] A full restore is completed on a separate disposable VPS.
- [ ] Restored database, customer artifacts, active release routing and Caddy TLS state are checked.
- [ ] Backup failure alerting and a named operator response are in place.
- [ ] Disk, container health, HTTP availability and certificate expiry monitoring are active.
- [ ] Rollback, failed deployment and host-reboot runbooks are exercised.

## PH-06.6: Private beta operating rules

Initial beta should be invitation-only and small (suggested starting cohort: 3–5 sites), with static sites only.

- No uptime SLA or availability guarantee until monitoring and operational evidence support it.
- No production-critical, regulated, high-risk or irreplaceable workloads.
- No arbitrary server-side execution, shell access, database hosting or mail hosting.
- No paid subscriptions until billing, refunds, tax and customer support processes are implemented and reviewed.
- Obtain explicit customer consent for beta limitations and planned maintenance windows.
- Define a data export and account/site termination procedure before onboarding.
- Review deployment failures, resource use, support requests and incidents weekly.
- Pause onboarding immediately if isolation, data integrity, TLS or backup integrity is in doubt.

## Release decision record

The release owner must record evidence and sign off each gate. A checkbox is not complete merely because a script exists.

| Gate | Required evidence | Status |
|---|---|---|
| PH-06.1 Host preflight and domain smoke tests | CI plus successful run on target host/domain | Tooling implemented; live run pending |
| PH-06.2 Operator-led provisioning | Endpoint and DB-backed tests implemented; live operator workflow pending | Code/CI complete |
| PH-06.3 Production infrastructure | VPS, host audit, provider firewall, DNS and TLS evidence | Host-audit tooling/CI complete; blocked: no production VPS or live evidence |
| PH-06.4 Customer and security | Isolation tests, access controls and policies | Pending |
| PH-06.5 Recovery and operations | Off-host backup and separate-host restore evidence | Blocked: no live repository or restore drill |
| PH-06.6 Private beta operations | Named owner, terms, support and cohort approval | Pending |

**Current decision: NO-GO for external customer beta.** PH-06.1 and PH-06.2 code and CI checks are complete. PH-06.3 now includes a read-only host security audit, but no live infrastructure, provider firewall/DNS evidence, production operator access path, off-host backup repository or recovery drill has been accepted. Keep production listeners private until PH-06.3 and PH-06.4 security reviews are complete.
