# Picho Hosting — PH-03 AI-native Deployment API

**Status:** API contract and intent persistence baseline  
**Provisioning:** Disabled. No customer code is built or executed.

## Objective

Provide one authenticated, versioned control-plane API that the Picho web console, CLI, Python SDK and Purple Idiot AI can share. An agent submits a declarative deployment intent and receives a stable deployment ID. It can then inspect that deployment without direct infrastructure access.

## API

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/api/v1/deployments` | Submit an authenticated deployment intent |
| GET | `/api/v1/deployments` | List the caller's deployments |
| GET | `/api/v1/deployments/{deployment_id}` | Read one caller-owned deployment |

Every endpoint requires a valid bearer token. Records are scoped to the authenticated subject. Creation requires an `Idempotency-Key` header.

### Request

```json
{
  "name": "demo-site",
  "repository_url": "https://github.com/example/demo-site",
  "branch": "main",
  "runtime": "python",
  "plan": "shared"
}
```

Allowed runtimes: `static`, `python`, `node`. Allowed plans: `shared`, `dedicated`. Repository URLs are HTTPS GitHub/GitLab URLs. Unknown request fields are rejected. Arbitrary build commands, Docker flags, secret values and environment injection are not accepted.

### Response

Creation returns HTTP 202 and a deployment ID with status `queued`. This means the intent was durably recorded; it does not mean a build has started or a site is live.

## Idempotency and persistence

Migration `001_deployments.sql` creates a tenant-scoped unique idempotency key and stores a SHA-256 fingerprint of the canonical request. Repeating a matching request returns the existing record. Reusing a key for a different request returns HTTP 409.

The API stores the intent and status and writes a deployment-intent-created event to the separate event table in the same database transaction. The event records the actor, tenant, event type and request fingerprint. Status transitions are not exposed to customers in this milestone; a future provisioner worker will own validated state transitions and append-only lifecycle events.

## Safety and trust boundaries

- The control plane does not mount the Docker socket and never runs customer commands.
- The API accepts only a constrained runtime enum and repository metadata.
- Tenant scoping is enforced in every read query.
- The API does not accept customer-provided secret values.
- The migration must be applied by a controlled operator before deployment endpoints are used. It creates a separate deployment event table; the application writes events but exposes no customer event-mutation endpoint.
- The current bootstrap operator identity is a single operator principal, not multi-tenant customer identity. A production customer account and organization model is required before external customer access.
- The next milestone is the isolated provisioner contract and audit/event model, followed by a sandboxed worker. No workload should be started by the API process.
