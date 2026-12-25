# Picho Hosting — PH-04 Provisioner Foundation

**Status:** Durable worker-queue and lease contract implemented.  
**Customer workload execution:** Disabled.  
**Production deployment:** Not authorized by this milestone.

## Why this milestone exists

PH-03 records deployment intents. PH-04 establishes the database coordination contract needed for multiple worker processes without allowing the API process to execute customer code.

## Durable queue and worker lease

Migration `002_provisioner_leases.sql` adds attempt counters, lease owner/token/expiry, safe error codes, and lifecycle timestamps.

The worker primitives in `app/worker_queue.py` provide:

- Atomic queue claim using PostgreSQL row locking and `SKIP LOCKED`.
- A unique lease token for each claim.
- Bounded lease durations (15–600 seconds).
- Token-fenced heartbeat.
- Token-fenced status transitions: accepted → building → ready/failed.
- Append-only lifecycle events for claims and transitions.
- Attempt limits recorded on the deployment.

A worker that has lost or outlived its lease cannot heartbeat or transition the job. This prevents stale workers from overwriting a newer worker's result.

## Deliberate security boundary

These primitives coordinate work only. They do not clone repositories, invoke shell commands, build images, start containers, mount volumes, or access a Docker socket. The next implementation step must supply a separately isolated build executor with enforced CPU, memory, process, storage, network and wall-clock limits.

The control-plane API must remain unable to reach a container runtime socket. A worker must not be considered safe merely because it runs in a separate process or container.

## Migration

Apply migrations in order from `products/picho/deploy`:

```powershell
docker compose exec -T db psql -U picho -d picho < ../control-plane/migrations/001_deployments.sql
docker compose exec -T db psql -U picho -d picho < ../control-plane/migrations/002_provisioner_leases.sql
```

Do not enable an executor or expose the service publicly based only on this queue foundation.

## Acceptance criteria

- Two workers cannot claim the same queued row concurrently.
- Lease token is required for heartbeat and transitions.
- Expired/stale lease cannot update a deployment.
- Unsupported lifecycle transitions are rejected.
- Final states clear lease ownership.
- Worker execution remains disabled until the isolated executor is independently reviewed and tested.
