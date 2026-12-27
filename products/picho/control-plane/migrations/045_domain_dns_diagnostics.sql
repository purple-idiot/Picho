-- PH-DOMAIN-08: append-only snapshots of read-only DNS diagnostic results.
-- This migration creates storage only; it performs no DNS/provider calls or customer data changes.
CREATE TABLE IF NOT EXISTS picho_domain_dns_diagnostics (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES picho_tenants(id) ON DELETE CASCADE,
    domain_connection_id UUID NOT NULL REFERENCES picho_domain_connections(id) ON DELETE CASCADE,
    overall_status TEXT NOT NULL CHECK (overall_status IN ('healthy','degraded','conflict','unavailable')),
    report JSONB NOT NULL CHECK (jsonb_typeof(report) = 'object'),
    checked_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS picho_domain_dns_diagnostics_history_idx
    ON picho_domain_dns_diagnostics (tenant_id, domain_connection_id, checked_at DESC);
