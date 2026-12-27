-- PH-DOMAIN-05: audit customer-authorized DNS record changes.
-- Metadata only; does not inspect or mutate provider DNS or existing customer data.
CREATE TABLE IF NOT EXISTS picho_domain_dns_audit (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES picho_tenants(id) ON DELETE CASCADE,
    domain_connection_id UUID NOT NULL REFERENCES picho_domain_connections(id) ON DELETE CASCADE,
    actor_identifier TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('create','update','delete')),
    provider_record_id TEXT,
    record_type TEXT,
    record_name TEXT,
    before_record JSONB,
    after_record JSONB,
    outcome TEXT NOT NULL CHECK (outcome IN ('pending','succeeded','failed')),
    error_code TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS picho_domain_dns_audit_tenant_created_idx
    ON picho_domain_dns_audit (tenant_id, domain_connection_id, created_at DESC);
