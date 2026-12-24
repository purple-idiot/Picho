-- PH-07: tenant-owned custom domains and DNS ownership challenges.
CREATE TABLE IF NOT EXISTS picho_domains (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES picho_tenants(id) ON DELETE CASCADE,
    site_id UUID NOT NULL REFERENCES picho_sites(id) ON DELETE CASCADE,
    hostname TEXT NOT NULL UNIQUE,
    verification_token TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'verified', 'disabled')),
    verified_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS picho_domains_tenant_created_idx
    ON picho_domains (tenant_id, created_at DESC);
