-- PH-MAIL: record the explicit Brevo DNS publication lifecycle.
-- Constraint-only change; no existing customer rows are modified.
ALTER TABLE picho_brevo_sender_domain_events
    DROP CONSTRAINT IF EXISTS picho_brevo_sender_domain_events_action_check;

ALTER TABLE picho_brevo_sender_domain_events
    ADD CONSTRAINT picho_brevo_sender_domain_events_action_check
    CHECK (action IN ('registration_prepared', 'status_refreshed', 'dns_publication'));
