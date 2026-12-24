# Picho Hosting — PH-08 Static Website Publishing

**Status:** Static publication implementation foundation  
**Dynamic runtimes:** Disabled  
**TLS:** Not enabled; verified custom domains currently serve HTTP only.

## Architecture

1. Customer uploads a ZIP archive. The control plane stores the original archive and its SHA-256 digest.
2. Customer requests publication. The API verifies the release belongs to the authenticated tenant and website, then queues a publication job.
3. The isolated publisher worker claims a job using a database lease and fencing token.
4. The worker verifies the archive digest, validates every entry, and extracts files into a temporary directory under a tenant/site/release-specific path.
5. The worker atomically renames the completed directory into its immutable release location.
6. Only after extraction succeeds does a single database transaction mark the release published and switch the website's active published-release pointer.
7. Nginx routes verified custom hostnames to the separate static origin. The origin uses a SELECT-only PostgreSQL role and a read-only mount of published files.

## Archive policy

- ZIP archives only; maximum compressed size 50 MiB.
- Maximum 10,000 entries, 100 MiB per file and 500 MiB total expanded content.
- Rejects absolute paths, traversal, Windows path separators used for traversal, duplicate/case-colliding paths, file/directory collisions, symlinks, special files, encrypted entries, corrupt content and reserved secret/config paths.
- Files are written with mode 0644; directories with mode 0755.
- Customer files are never executed. This milestone serves static content only.

## API

| Method | Endpoint | Purpose |
|---|---|---|
| GET | /api/v1/customer/sites/{site_id}/publications | Release publication status |
| POST | /api/v1/customer/sites/{site_id}/releases/{release_id}/publish | Queue or activate a release |
| POST | /api/v1/customer/sites/{site_id}/releases/{release_id}/rollback | Atomically restore an already published release |

A first-time publish is asynchronous. The existing live release remains active until the publisher finishes successfully. A failed publication does not replace the live release. Rollback is restricted to an already published release belonging to the same tenant and website.

## Service isolation

- Publisher: no public network, no Docker socket, non-root, read-only container root, read-only archive volume and one dedicated writable static-site volume.
- Origin: no archive write access, read-only static-site volume, read-only database role limited to the domain/site/release tables, no public port.
- Nginx: routes verified custom hostnames to the origin; the default host continues to serve the Picho control plane.

## Remaining before production

- HTTPS certificate issuance and renewal.
- Public DNS automation and Cloudflare integration.
- Read-only database credential rotation and secret management.
- Resource quotas, request rate limits, malware/content abuse controls, backup/restore tests, monitoring and operational alerts.
- Customer email verification, MFA, account recovery and billing.
- Dynamic application runtimes remain a separate future product and require a separately isolated execution platform.
