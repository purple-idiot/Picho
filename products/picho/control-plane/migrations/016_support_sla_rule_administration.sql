-- PH-10.3.4.7: operator-managed SLA warning and escalation rules.
CREATE TABLE IF NOT EXISTS picho_support_sla_rule_audit_events (
    id UUID PRIMARY KEY,
    rule_id UUID NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('created','updated','enabled','disabled')),
    actor_identifier TEXT NOT NULL,
    previous_values JSONB NOT NULL DEFAULT '{}'::jsonb
        CHECK (jsonb_typeof(previous_values) = 'object'),
    new_values JSONB NOT NULL DEFAULT '{}'::jsonb
        CHECK (jsonb_typeof(new_values) = 'object'),
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS picho_support_sla_rule_audit_time_idx
    ON picho_support_sla_rule_audit_events (rule_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS picho_support_sla_rule_audit_recent_idx
    ON picho_support_sla_rule_audit_events (occurred_at DESC);
