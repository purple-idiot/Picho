-- PH-MAIL-07: allow the customer mail-domain deletion lifecycle in audit and outbox.
ALTER TABLE picho_mail_audit_events
    DROP CONSTRAINT IF EXISTS picho_mail_audit_events_action_check;
ALTER TABLE picho_mail_audit_events
    ADD CONSTRAINT picho_mail_audit_events_action_check
    CHECK (action IN (
        'domain_created','domain_suspended','domain_reactivated',
        'mailbox_created','mailbox_password_changed','mailbox_quota_changed',
        'mailbox_suspended','mailbox_reactivated','mailbox_deleted','alias_created',
        'mail_provisioning_retried','mail_abuse_reported','mail_abuse_report_updated',
        'mail_domain_deletion_requested'
    ));

ALTER TABLE picho_mail_provisioning_jobs
    DROP CONSTRAINT IF EXISTS picho_mail_provisioning_jobs_action_check;
ALTER TABLE picho_mail_provisioning_jobs
    ADD CONSTRAINT picho_mail_provisioning_jobs_action_check
    CHECK (action IN (
        'mailbox_create','mailbox_password_change','mailbox_quota_change',
        'mailbox_suspend','mailbox_reactivate','mailbox_delete','alias_create',
        'domain_delete'
    ));
