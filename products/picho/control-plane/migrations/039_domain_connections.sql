-- PH-DOMAIN-01: keep domain connection onboarding distinct from website and mail domains.
-- This migration creates metadata only; it performs no provider or DNS operations.
CREATE TABLE IF NOT EXISTS picho_domain_connections (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES picho_tenants(id) ON DELETE CASCADE,
    site_id UUID,
    hostname TEXT NOT NULL UNIQUE,
    connection_type TEXT NOT NULL CHECK (connection_type IN ('ns', 'txt')),
    status TEXT NOT NULL CHECK (status IN (
        'pending_zone_provisioning',
        'pending_txt_verification',
        'awaiting_nameserver_delegation',
        'active',
        'failed',
        'disabled'
    )),
    verification_token TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT picho_domain_connections_site_tenant_fk
        FOREIGN KEY (site_id, tenant_id)
        REFERENCES picho_sites(id, tenant_id)
        ON DELETE SET NULL (site_id),
    CONSTRAINT picho_domain_connections_type_state_ck CHECK (
        (connection_type = 'ns' AND verification_token IS NULL
            AND status IN ('pending_zone_provisioning','awaiting_nameserver_delegation','active','failed','disabled'))
        OR
        (connection_type = 'txt' AND status IN ('pending_txt_verification','active','failed','disabled'))
    )
);
CREATE INDEX IF NOT EXISTS picho_domain_connections_tenant_created_idx
    ON picho_domain_connections (tenant_id, created_at DESC);
