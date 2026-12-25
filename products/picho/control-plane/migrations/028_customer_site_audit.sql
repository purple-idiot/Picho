-- PH-11: durable audit trail for customer website lifecycle operations.
CREATE TABLE IF NOT EXISTS picho_site_audit (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    site_id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    action TEXT NOT NULL CHECK (action IN (
        'metadata_updated',
        'suspended',
        'reactivated',
        'deleted'
    )),
    actor TEXT NOT NULL,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS picho_site_audit_tenant_site_created_idx
    ON picho_site_audit (tenant_id, site_id, created_at DESC);
