-- PH-MAIL-04: encrypted DKIM key custody and adapter provisioning.
ALTER TABLE picho_mail_domains
 ADD COLUMN IF NOT EXISTS dkim_selector TEXT,
 ADD COLUMN IF NOT EXISTS dkim_public_key TEXT,
 ADD COLUMN IF NOT EXISTS dkim_private_key_ciphertext TEXT,
 ADD COLUMN IF NOT EXISTS dkim_private_key_nonce TEXT,
 ADD COLUMN IF NOT EXISTS dkim_status TEXT NOT NULL DEFAULT 'not_configured'
   CHECK(dkim_status IN ('not_configured','queued','configured','failed'));
ALTER TABLE picho_mail_provisioning_jobs
 DROP CONSTRAINT IF EXISTS picho_mail_provisioning_jobs_action_check;
ALTER TABLE picho_mail_provisioning_jobs
 ADD CONSTRAINT picho_mail_provisioning_jobs_action_check
 CHECK(action IN ('mailbox_create','mailbox_password_change','mailbox_quota_change',
 'mailbox_suspend','mailbox_reactivate','mailbox_delete','alias_create','domain_dkim_configure'));

ALTER TABLE picho_mail_audit_events
 DROP CONSTRAINT IF EXISTS picho_mail_audit_events_action_check;
ALTER TABLE picho_mail_audit_events
 ADD CONSTRAINT picho_mail_audit_events_action_check
 CHECK(action IN ('domain_created','mailbox_created','mailbox_password_changed',
 'mailbox_quota_changed','mailbox_suspended','mailbox_reactivated','mailbox_deleted',
 'alias_created','domain_verification_challenge','domain_verified',
 'domain_dkim_key_generated','mail_provisioning_retried','domain_suspended','domain_reactivated'));
