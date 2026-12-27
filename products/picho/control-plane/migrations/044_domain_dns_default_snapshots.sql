-- PH-DOMAIN-06: immutable snapshots of defaults created by Picho.
-- Existing customer DNS and historical records are not read or modified by this migration.
CREATE TABLE IF NOT EXISTS picho_domain_dns_default_snapshots (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES picho_tenants(id) ON DELETE CASCADE,
    domain_connection_id UUID NOT NULL REFERENCES picho_domain_connections(id) ON DELETE CASCADE,
    provider_name TEXT NOT NULL,
    provider_record_id TEXT NOT NULL,
    active_provider_record_id TEXT NOT NULL,
    record_type TEXT NOT NULL CHECK (record_type IN ('A','AAAA','CNAME','MX','TXT','SRV')),
    record_name TEXT NOT NULL,
    record_content TEXT,
    record_data JSONB,
    ttl INTEGER NOT NULL DEFAULT 1 CHECK (ttl = 1 OR ttl BETWEEN 60 AND 86400),
    proxied BOOLEAN NOT NULL DEFAULT FALSE,
    priority INTEGER,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (domain_connection_id, provider_record_id),
    CHECK (record_type <> 'SRV' OR jsonb_typeof(record_data) = 'object')
);
CREATE INDEX IF NOT EXISTS picho_domain_dns_default_snapshots_connection_idx
    ON picho_domain_dns_default_snapshots (tenant_id, domain_connection_id, record_name, record_type);

CREATE TABLE IF NOT EXISTS picho_domain_dns_recovery_audit (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES picho_tenants(id) ON DELETE CASCADE,
    domain_connection_id UUID NOT NULL REFERENCES picho_domain_connections(id) ON DELETE CASCADE,
    snapshot_id UUID REFERENCES picho_domain_dns_default_snapshots(id) ON DELETE SET NULL,
    actor_identifier TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action = 'restore'),
    provider_record_id TEXT,
    before_record JSONB,
    after_record JSONB,
    outcome TEXT NOT NULL CHECK (outcome IN ('pending','succeeded','failed')),
    error_code TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS picho_domain_dns_recovery_audit_tenant_created_idx
    ON picho_domain_dns_recovery_audit (tenant_id, domain_connection_id, created_at DESC);
