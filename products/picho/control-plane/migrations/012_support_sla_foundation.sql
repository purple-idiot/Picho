-- PH-10.3.4.1: durable SLA policy, per-ticket state and audit foundation.
-- Target values are business minutes. Calendar-aware deadline calculation is added
-- by the subsequent SLA engine milestone; this migration does not promise defaults.

CREATE TABLE IF NOT EXISTS picho_support_sla_policies (
    id UUID PRIMARY KEY,
    tenant_id UUID REFERENCES picho_tenants(id) ON DELETE CASCADE,
    priority TEXT NOT NULL CHECK (priority IN ('low','normal','high','urgent')),
    response_target_minutes INTEGER NOT NULL CHECK (response_target_minutes > 0),
    resolution_target_minutes INTEGER NOT NULL CHECK (resolution_target_minutes > 0),
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- One platform default per priority, with optional tenant-specific overrides.
CREATE UNIQUE INDEX IF NOT EXISTS picho_support_sla_policy_global_priority_uidx
    ON picho_support_sla_policies (priority)
    WHERE tenant_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS picho_support_sla_policy_tenant_priority_uidx
    ON picho_support_sla_policies (tenant_id, priority)
    WHERE tenant_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS picho_support_sla_policy_tenant_enabled_idx
    ON picho_support_sla_policies (tenant_id, enabled);

CREATE TABLE IF NOT EXISTS picho_support_ticket_sla (
    ticket_id UUID PRIMARY KEY REFERENCES picho_support_tickets(id) ON DELETE CASCADE,
    policy_id UUID REFERENCES picho_support_sla_policies(id) ON DELETE SET NULL,
    priority TEXT NOT NULL CHECK (priority IN ('low','normal','high','urgent')),
    response_target_minutes INTEGER NOT NULL CHECK (response_target_minutes > 0),
    resolution_target_minutes INTEGER NOT NULL CHECK (resolution_target_minutes > 0),
    state TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active','paused','completed')),
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    first_response_due_at TIMESTAMPTZ,
    resolution_due_at TIMESTAMPTZ,
    first_responded_at TIMESTAMPTZ,
    resolved_at TIMESTAMPTZ,
    response_breached_at TIMESTAMPTZ,
    resolution_breached_at TIMESTAMPTZ,
    paused_at TIMESTAMPTZ,
    accumulated_pause_seconds BIGINT NOT NULL DEFAULT 0
        CHECK (accumulated_pause_seconds >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK ((state = 'paused') = (paused_at IS NOT NULL)),
    CHECK (first_responded_at IS NULL OR first_responded_at >= started_at),
    CHECK (resolved_at IS NULL OR resolved_at >= started_at)
);
CREATE INDEX IF NOT EXISTS picho_support_ticket_sla_response_due_idx
    ON picho_support_ticket_sla (first_response_due_at)
    WHERE state = 'active' AND first_responded_at IS NULL;
CREATE INDEX IF NOT EXISTS picho_support_ticket_sla_resolution_due_idx
    ON picho_support_ticket_sla (resolution_due_at)
    WHERE state = 'active' AND resolved_at IS NULL;
CREATE INDEX IF NOT EXISTS picho_support_ticket_sla_state_idx
    ON picho_support_ticket_sla (state, updated_at DESC);

CREATE TABLE IF NOT EXISTS picho_support_sla_audit_events (
    id UUID PRIMARY KEY,
    ticket_id UUID NOT NULL REFERENCES picho_support_tickets(id) ON DELETE CASCADE,
    event_type TEXT NOT NULL CHECK (event_type IN (
        'policy_assigned','policy_changed','priority_changed',
        'deadlines_calculated','response_met','response_breached',
        'resolution_met','resolution_breached','paused','resumed',
        'ticket_resolved','ticket_reopened'
    )),
    actor_role TEXT NOT NULL CHECK (actor_role IN ('customer','operator','system')),
    actor_identifier TEXT,
    details JSONB NOT NULL DEFAULT '{}'::jsonb
        CHECK (jsonb_typeof(details) = 'object'),
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS picho_support_sla_audit_ticket_time_idx
    ON picho_support_sla_audit_events (ticket_id, occurred_at DESC);
