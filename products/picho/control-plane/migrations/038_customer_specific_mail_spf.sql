-- PH-MAIL: store the customer-approved SPF policy per mail domain.
-- No default is assigned: external sending providers differ by customer.
ALTER TABLE picho_mail_domains
    ADD COLUMN IF NOT EXISTS spf_record TEXT;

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
        'mail_dns_initially_propagated','mail_spf_policy_configured'
    ));
