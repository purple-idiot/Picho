# Picho Hosting — PH-06 Website Release Archive Registry

**Status:** Tenant-scoped archive and release-selection foundation  
**Publishing:** Not enabled. Stored archives are not extracted or served to the public.

## Delivered

- Customer can upload a ZIP archive to a website project they own.
- Upload limit is 50 MiB; declared archive expansion is limited to 500 MiB and 10,000 entries.
- ZIP integrity is checked. Encrypted archives, corrupt archives, symlinks and traversal paths are rejected.
- SHA-256 is calculated server-side. Duplicate content for the same website returns the existing release record.
- Archive bytes are stored under a generated UUID filename in the persistent picho_artifacts volume, not under the supplied filename.
- Release metadata is stored in PostgreSQL and scoped by tenant and website.
- Customer can list releases and select a previously uploaded release. Selecting an older release changes the selected release metadata, providing the data model for a future rollback/publish workflow.

## API

| Method | Endpoint | Purpose |
|---|---|---|
| POST | /api/v1/customer/sites/{site_id}/releases | Upload a ZIP archive |
| GET | /api/v1/customer/sites/{site_id}/releases | List a site's release history |
| POST | /api/v1/customer/sites/{site_id}/releases/{release_id}/select | Select a release version |

Every route requires a customer bearer token. The tenant ID is taken from the verified token; a caller cannot supply another tenant ID. A site/release outside the caller's tenant is not returned or selected.

## Operational boundary

The API stores the original ZIP archive only. It does not extract archive contents, run build steps, execute scripts, create a static site origin, publish files, configure domains or change public traffic. The selected release is a database pointer only.

The archive volume must be backed up with the PostgreSQL database. Removing the picho_artifacts volume deletes uploaded archives. The control-plane container remains non-root and read-only except for this dedicated mounted volume.

## Verification

The test suite covers valid/invalid ZIPs, path traversal rejection, ZIP-only upload checks and tenant scoping. CI validates the migration chain through 004, the Docker Compose configuration, API tests and console JavaScript syntax.
