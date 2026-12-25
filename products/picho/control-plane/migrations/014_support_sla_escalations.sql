-- PH-10.3.4.3: extend the internal support outbox for SLA escalation events.
ALTER TABLE picho_notification_outbox
    DROP CONSTRAINT IF EXISTS picho_notification_outbox_event_type_check;
ALTER TABLE picho_notification_outbox
    ADD CONSTRAINT picho_notification_outbox_event_type_check
    CHECK (event_type IN (
        'ticket_created','customer_replied','operator_replied',
        'sla_response_breached','sla_resolution_breached'
    ));
