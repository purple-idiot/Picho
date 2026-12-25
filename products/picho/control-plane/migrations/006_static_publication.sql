-- PH-08: isolated static publication jobs and immutable published release pointers.
ALTER TABLE picho_site_releases
    ADD COLUMN IF NOT EXISTS publish_status TEXT NOT NULL DEFAULT 'not_published'
        CHECK (publish_status IN ('not_published', 'queued', 'processing', 'published', 'failed')),
    ADD COLUMN IF NOT EXISTS published_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS publish_error_code TEXT;

ALTER TABLE picho_sites
    ADD COLUMN IF NOT EXISTS published_release_id UUID
        REFERENCES picho_site_releases(id) ON DELETE SET NULL;

CREATE TABLE IF NOT EXISTS picho_publication_jobs (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES picho_tenants(id) ON DELETE CASCADE,
    site_id UUID NOT NULL REFERENCES picho_sites(id) ON DELETE CASCADE,
    release_id UUID NOT NULL REFERENCES picho_site_releases(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'processing', 'published', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    lease_expires_at TIMESTAMPTZ,
    lease_token UUID,
    error_code TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (release_id)
);
CREATE INDEX IF NOT EXISTS picho_publication_jobs_claim_idx
    ON picho_publication_jobs (status, lease_expires_at, created_at);
