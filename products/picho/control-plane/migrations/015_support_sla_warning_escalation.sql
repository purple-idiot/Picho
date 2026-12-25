-- PH-10.3.4.6: business-calendar-aware SLA warning and escalation rules.
ALTER TABLE picho_support_ticket_sla
    ADD COLUMN IF NOT EXISTS business_calendar_id UUID
    REFERENCES picho_support_business_calendars(id) ON DELETE SET NULL;

-- Preserve monitoring for tickets created before this migration.
UPDATE picho_support_ticket_sla AS sla
SET business_calendar_id = COALESCE(
    (SELECT policy.business_calendar_id
       FROM picho_support_sla_policies AS policy
      WHERE policy.id=sla.policy_id AND policy.enabled=TRUE),
    (SELECT calendar.id
       FROM picho_support_business_calendars AS calendar
      WHERE calendar.enabled=TRUE AND calendar.is_default=TRUE
        AND calendar.tenant_id=ticket.tenant_id
      LIMIT 1),
    (SELECT calendar.id
       FROM picho_support_business_calendars AS calendar
      WHERE calendar.enabled=TRUE AND calendar.is_default=TRUE
        AND calendar.tenant_id IS NULL
      LIMIT 1)
)
FROM picho_support_tickets AS ticket
WHERE ticket.id=sla.ticket_id AND sla.business_calendar_id IS NULL;

ALTER TABLE picho_support_sla_audit_events
    DROP CONSTRAINT IF EXISTS picho_support_sla_audit_events_event_type_check;
ALTER TABLE picho_support_sla_audit_events
    ADD CONSTRAINT picho_support_sla_audit_events_event_type_check
    CHECK (event_type IN (
        'policy_assigned','policy_changed','priority_changed','deadlines_calculated',
        'response_met','response_breached','resolution_met','resolution_breached',
        'paused','resumed','ticket_resolved','ticket_reopened',
        'response_warning','resolution_warning',
        'response_escalated','resolution_escalated'
    ));

ALTER TABLE picho_notification_outbox
    DROP CONSTRAINT IF EXISTS picho_notification_outbox_event_type_check;
ALTER TABLE picho_notification_outbox
    ADD CONSTRAINT picho_notification_outbox_event_type_check
    CHECK (event_type IN (
        'ticket_created','customer_replied','operator_replied',
        'sla_response_breached','sla_resolution_breached',
        'sla_response_warning','sla_resolution_warning',
        'sla_response_escalated','sla_resolution_escalated'
    ));

CREATE TABLE IF NOT EXISTS picho_support_sla_escalation_rules (
    id UUID PRIMARY KEY,
    priority TEXT NOT NULL CHECK (priority IN ('low','normal','high','urgent')),
    metric TEXT NOT NULL CHECK (metric IN ('response','resolution')),
    trigger_type TEXT NOT NULL CHECK (trigger_type IN ('before_deadline','after_breach')),
    threshold_business_minutes INTEGER NOT NULL CHECK (threshold_business_minutes > 0),
    escalation_level SMALLINT NOT NULL CHECK (escalation_level BETWEEN 1 AND 10),
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE(priority,metric,trigger_type,threshold_business_minutes,escalation_level)
);
CREATE INDEX IF NOT EXISTS picho_support_sla_escalation_rules_active_idx
    ON picho_support_sla_escalation_rules(priority,metric,trigger_type,threshold_business_minutes)
    WHERE enabled=TRUE;

CREATE INDEX IF NOT EXISTS picho_support_ticket_sla_calendar_idx
    ON picho_support_ticket_sla(business_calendar_id)
    WHERE business_calendar_id IS NOT NULL;
