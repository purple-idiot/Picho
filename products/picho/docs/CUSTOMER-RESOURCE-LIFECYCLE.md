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

| Operation | API | Behaviour |
|---|---|---|
| Add | `POST /api/v1/customer/domains` | Creates a pending domain for a website in the same tenant. |
| List | `GET /api/v1/customer/domains` | Lists tenant-owned domains and associated website information. |
| Verify | `POST /api/v1/customer/domains/{domain_id}/verify` | Checks the current TXT challenge only while the domain is pending. Disabled domains stay disabled; create a new registration to re-onboard a removed hostname. |
| Regenerate challenge | `POST /api/v1/customer/domains/{domain_id}/regenerate-token` | Pending domains only; old token is replaced and the change is audited. |
| Reassign | `PATCH /api/v1/customer/domains/{domain_id}` | Moves a domain to another website in the same tenant. A verified domain can move only to an active website with a published release. |
| Delete pending | `DELETE /api/v1/customer/domains/{domain_id}` | Removes a pending registration. |
| Disable verified | `POST /api/v1/customer/domains/{domain_id}/disable` | Stops routing and prevents new TLS authorization for the hostname. |
| Delete disabled | `DELETE /api/v1/customer/domains/{domain_id}/disabled` | Permanently removes a domain only after it has been disabled. |

The DNS ownership challenge is a TXT record:
- Type: `TXT`
- Owner/name: `_picho-verification.<hostname>`
- Value: the exact `verification_token` returned by the API.

Domain disable, reassignment, token regeneration and deletion are recorded in `picho_domain_audit`. The static origin resolves only verified domains associated with active sites and published releases.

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
