-- PH-MAIL: durable trigger for end-to-end NS domain mail setup.
-- Schema-only; existing customer rows and queued jobs are preserved.
ALTER TABLE picho_mail_provisioning_jobs
    DROP CONSTRAINT IF EXISTS picho_mail_provisioning_jobs_action_check;
ALTER TABLE picho_mail_provisioning_jobs
    ADD CONSTRAINT picho_mail_provisioning_jobs_action_check
    CHECK (action IN ('mailbox_create','mailbox_password_change','mailbox_quota_change',
      'mailbox_suspend','mailbox_reactivate','mailbox_delete','alias_create',
      'domain_dkim_configure','domain_setup'));
