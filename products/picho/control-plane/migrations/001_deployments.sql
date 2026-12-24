-- PH-03: declarative deployment intents and idempotency.
-- Apply with a controlled migration process before enabling deployment endpoints.
CREATE TABLE IF NOT EXISTS picho_deployments (
    id UUID PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    request_hash CHAR(64) NOT NULL,
    request JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'accepted', 'building', 'ready', 'failed', 'cancelled')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS picho_deployments_tenant_created_idx
    ON picho_deployments (tenant_id, created_at DESC);

-- Immutable-by-application audit trail for deployment intent creation.
CREATE TABLE IF NOT EXISTS picho_deployment_events (
    id UUID PRIMARY KEY,
    deployment_id UUID NOT NULL REFERENCES picho_deployments(id),
    tenant_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    actor TEXT NOT NULL,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS picho_deployment_events_tenant_created_idx
    ON picho_deployment_events (tenant_id, created_at DESC);
CREATE INDEX IF NOT EXISTS picho_deployment_events_deployment_created_idx
    ON picho_deployment_events (deployment_id, created_at ASC);
