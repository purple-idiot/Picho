-- PH-06: tenant-scoped immutable release archive registry.
CREATE TABLE IF NOT EXISTS picho_site_releases (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES picho_tenants(id) ON DELETE CASCADE,
    site_id UUID NOT NULL REFERENCES picho_sites(id) ON DELETE CASCADE,
    original_filename TEXT NOT NULL,
    storage_key TEXT NOT NULL UNIQUE,
    sha256 CHAR(64) NOT NULL,
    size_bytes BIGINT NOT NULL CHECK (size_bytes > 0),
    status TEXT NOT NULL DEFAULT 'uploaded' CHECK (status IN ('uploaded', 'selected', 'archived')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (site_id, sha256)
);
ALTER TABLE picho_sites
    ADD COLUMN IF NOT EXISTS selected_release_id UUID REFERENCES picho_site_releases(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS picho_site_releases_tenant_site_created_idx
    ON picho_site_releases (tenant_id, site_id, created_at DESC);
