-- PH-07 recovery and deletion audit trail.
CREATE TABLE IF NOT EXISTS picho_domain_audit (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    domain_id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    hostname TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('verification_token_regenerated','pending_domain_deleted','operator_domain_deleted')),
    actor TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS picho_domain_audit_domain_created_idx
    ON picho_domain_audit (domain_id, created_at DESC);
