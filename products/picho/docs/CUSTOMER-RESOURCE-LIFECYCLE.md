# Customer Resource Lifecycle

This document describes the implemented customer-facing resource lifecycle in the Picho control plane. All customer endpoints require a customer bearer token and derive the tenant identifier from the authenticated identity; request bodies cannot select another tenant.

## Websites

| Operation | API | Behaviour |
|---|---|---|
| List | `GET /api/v1/customer/sites` | Lists only websites owned by the authenticated tenant. |
| Create | `POST /api/v1/customer/sites` | Creates a website project. |
| Edit | `PATCH /api/v1/customer/sites/{site_id}` | Updates name, slug and supported plan. Duplicate tenant slugs return conflict. |
| Suspend | `POST /api/v1/customer/sites/{site_id}/suspend` | Allowed only for an active site. Public origin resolution stops serving the site. |
| Reactivate | `POST /api/v1/customer/sites/{site_id}/reactivate` | Allowed only for a suspended site with a published release. |
| Delete | `DELETE /api/v1/customer/sites/{site_id}` | Allowed only when no domain, release or publication-job dependencies exist. Otherwise returns conflict. |

Site lifecycle changes and metadata edits are written to `picho_site_audit`. The audit record is retained after site deletion. Deletion does not cascade through customer content or silently orphan stored release artifacts.

## Domains

Picho has two deliberately separate onboarding modes. Both use the tenant-scoped domain-connections API; the retired `/api/v1/customer/domains` API is not used.

| Operation | API | Behaviour |
|---|---|---|
| Register | `POST /api/v1/customer/domain-connections` | Saves a domain, selected `ns` or `txt` mode, and optional same-tenant website association. Registration itself does not call Cloudflare. |
| List | `GET /api/v1/customer/domain-connections` | Lists only the authenticated tenant's domain connections. |
| NS zone provisioning | `POST /api/v1/customer/domain-connections/{id}/provision-zone` | Creates or reuses the dedicated Cloudflare zone and returns its assigned nameservers. |
| NS activation | `POST /api/v1/customer/domain-connections/{id}/verify-nameservers` | Verifies Cloudflare zone state, public nameserver delegation and authoritative DNS before activating DNS management. |
| TXT instructions | `GET /api/v1/customer/domain-connections/{id}/dns-instructions` | Returns the exact ownership TXT challenge and read-only website/mail routing guidance. |
| TXT verification | `POST /api/v1/customer/domain-connections/{id}/verify` | Checks the exact externally published ownership TXT value. It does not create a Cloudflare zone or write DNS. |
| Diagnostics | `GET /api/v1/customer/domain-connections/{id}/dns-diagnostics` | Read-only DNS checks and delegation status. |
| Remove pending registration | `DELETE /api/v1/customer/domain-connections/{id}` | Marks a pending/failed registration disabled; it does not delete Cloudflare zones, DNS records or audit history. |

### NS mode

- Picho provisions a dedicated Cloudflare zone and returns the assigned nameservers.
- The customer changes nameservers at their registrar.
- Picho activates DNS management only after the zone is active, public delegation matches the assigned nameservers, and authoritative DNS responds.
- Website association is tenant-scoped. Picho never guesses between multiple eligible websites.
- On NS activation, Picho automatically adds apex and `www` A records using `PICHO_PUBLIC_IPV4`; optional AAAA records use `PICHO_PUBLIC_IPV6`. Exact existing records are reused, while differing values, TTL/proxy settings, or CNAME conflicts are reported for review and never overwritten.
- DNS may be ready before a website is published. Picho serves content and authorizes HTTPS only after the verified domain is associated with the tenant's selected, published website release.
- Website DNS defaults are an initial provisioning action, not a reconciliation loop that restores customer-edited or deleted records. Customers can explicitly manage DNS; Picho leaves later edits untouched.
- Customer DNS edits are explicit, tenant-scoped operations and are audited. Picho does not silently restore defaults after a customer changes or deletes them.
- Mail DNS and Brevo are separate from website hosting and are conditional on explicit mail-hosting selection and operator readiness.

### TXT mode

- Picho generates the exact `_picho-verification.<hostname>` TXT challenge.
- The customer publishes the record at their existing DNS provider.
- Picho verifies the exact value and reports missing, conflicting or unavailable DNS answers.
- After verification, the customer can associate the domain with a website. Picho creates only the internal verified-hostname mapping when that website has a published release; if publication happens later, the publication lifecycle completes the mapping.
- An unassigned domain can be associated with a website later from the customer domain-connections page.
- Picho does not create a Cloudflare zone, change nameservers, write or delete customer DNS records, or register the domain with Brevo in TXT mode.
- Website routing instructions use the configured Picho HTTPS ingress target. The customer remains responsible for publishing the appropriate CNAME or apex ALIAS/ANAME/flattened record.

The static origin serves only verified hostnames mapped to an active website with a published release. A domain ownership check alone does not make an unpublished website live.

## Releases and publication

- Releases are immutable validated ZIP archives. Uploads are tenant/site scoped and SHA-256 identified.
- Customers can list release history, select a release, publish it, and roll back to a previously published release. Rollback updates both selected and live release pointers atomically, records an audit event, and preserves a suspended site's status.
- Publication jobs expose queued, processing, published and failed states; publication failures include an error code.
- Customer release deletion is intentionally not offered. Historical and live release archives are retained; a website with any release or publication-job dependency cannot be deleted. A future retention/deletion workflow must explicitly retire routing and published pointers before removing stored artifacts.
- Suspending a website prevents origin delivery even if its published release remains recorded. Reactivation requires a published release.

## Deployment intents

Deployment requests are declarative intents, not running deployments. Customers can submit and list their own intents, edit queued intents, cancel queued intents, and retry failed intents. These operations change only the persisted intent and its audit events; they do not start, stop, or rebuild a workload. The platform does not currently build or execute Node.js/Python workloads, so queued intent state must not be presented as a completed deployment.

## Operational boundaries

- Cross-tenant resource IDs return not-found or conflict responses and do not disclose another tenant's records.
- Verified-domain removal is a two-step disable-then-delete operation.
- Website deletion is blocked while domains, releases or publication jobs remain.
- Customer lifecycle actions, including release rollback, are audited where they change persistent site or domain state.
- This document describes implemented static hosting/resource operations; it is not a claim that dynamic workload hosting, billing or overall production qualification is complete.
