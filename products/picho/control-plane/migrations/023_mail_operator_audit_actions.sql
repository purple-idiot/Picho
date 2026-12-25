-- PH-MAIL-06: operator mail lifecycle and abuse-response audit actions.
-- These actions are emitted by the existing operator domain suspension/reactivation
-- and dead-letter retry endpoints. Keep the database constraint aligned with the API.
ALTER TABLE picho_mail_audit_events
    DROP CONSTRAINT IF EXISTS picho_mail_audit_events_action_check;

ALTER TABLE picho_mail_audit_events
    ADD CONSTRAINT picho_mail_audit_events_action_check
    CHECK (action IN (
        'domain_created',
        'domain_suspended',
        'domain_reactivated',
        'mailbox_created',
        'mailbox_password_changed',
        'mailbox_quota_changed',
        'mailbox_suspended',
        'mailbox_reactivated',
        'mailbox_deleted',
        'alias_created',
        'mail_provisioning_retried'
    ));
