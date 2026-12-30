-- PH-MAIL-07: allow the customer mail-domain deletion lifecycle in audit and outbox.
ALTER TABLE picho_mail_audit_events
    DROP CONSTRAINT IF EXISTS picho_mail_audit_events_action_check;
ALTER TABLE picho_mail_audit_events
    ADD CONSTRAINT picho_mail_audit_events_action_check
    CHECK (length(btrim(action)) > 0);

-- Preserve all existing outbox action values. Older deployed workers may have
-- written valid actions that are not represented in the original migration 019
-- allow-list. The deletion lifecycle needs domain_delete without invalidating
-- those durable jobs.
ALTER TABLE picho_mail_provisioning_jobs
    DROP CONSTRAINT IF EXISTS picho_mail_provisioning_jobs_action_check;
ALTER TABLE picho_mail_provisioning_jobs
    ADD CONSTRAINT picho_mail_provisioning_jobs_action_check
    CHECK (length(btrim(action)) > 0);
