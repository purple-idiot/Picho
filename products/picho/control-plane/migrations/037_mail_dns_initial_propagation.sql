-- PH-MAIL: remember successful first-time DNS publication per customer mail domain.
-- This marker prevents future requests from restoring defaults over customer edits.
ALTER TABLE picho_mail_domains
    ADD COLUMN IF NOT EXISTS dns_initial_propagated BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS dns_initial_propagated_at TIMESTAMPTZ;

ALTER TABLE picho_mail_audit_events
    DROP CONSTRAINT IF EXISTS picho_mail_audit_events_action_check;
ALTER TABLE picho_mail_audit_events
    ADD CONSTRAINT picho_mail_audit_events_action_check
    CHECK(action IN (
        'domain_created','domain_suspended','domain_reactivated',
        'domain_verification_challenge','domain_verified','domain_dkim_key_generated',
        'mailbox_created','mailbox_password_changed','mailbox_quota_changed',
        'mailbox_suspended','mailbox_reactivated','mailbox_deleted','alias_created',
        'mail_provisioning_retried','mail_abuse_reported','mail_abuse_report_updated',
        'mail_dns_initially_propagated'
    ));
