-- PH-MAIL-06: operator complaint intake and mail operations alert lifecycle.
ALTER TABLE picho_mail_audit_events
    DROP CONSTRAINT IF EXISTS picho_mail_audit_events_action_check;
ALTER TABLE picho_mail_audit_events
    ADD CONSTRAINT picho_mail_audit_events_action_check
    CHECK (action IN (
        'domain_created','domain_suspended','domain_reactivated',
        'mailbox_created','mailbox_password_changed','mailbox_quota_changed',
        'mailbox_suspended','mailbox_reactivated','mailbox_deleted','alias_created',
        'mail_provisioning_retried','mail_abuse_reported','mail_abuse_report_updated'
    ));

CREATE TABLE IF NOT EXISTS picho_mail_abuse_reports (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES picho_tenants(id) ON DELETE CASCADE,
    domain_id UUID,
    mailbox_id UUID,
    source TEXT NOT NULL CHECK (source IN ('provider_feedback_loop','customer_report','operator_report','external_provider')),
    category TEXT NOT NULL CHECK (category IN ('spam','phishing','malware','spoofing','abuse','delivery','other')),
    provider_reference TEXT,
    recipient_address TEXT,
    summary TEXT NOT NULL CHECK (char_length(summary) BETWEEN 1 AND 1000),
    status TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new','investigating','actioned','dismissed')),
    resolution_note TEXT,
    created_by TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    FOREIGN KEY (domain_id,tenant_id) REFERENCES picho_mail_domains(id,tenant_id),
    FOREIGN KEY (mailbox_id,tenant_id) REFERENCES picho_mailboxes(id,tenant_id),
    CHECK (domain_id IS NOT NULL OR mailbox_id IS NOT NULL),
    CHECK (provider_reference IS NULL OR char_length(provider_reference) BETWEEN 1 AND 255),
    CHECK (resolution_note IS NULL OR char_length(resolution_note) <= 1000)
);
CREATE UNIQUE INDEX IF NOT EXISTS picho_mail_abuse_provider_ref_uq
    ON picho_mail_abuse_reports(provider_reference)
    WHERE provider_reference IS NOT NULL;
CREATE INDEX IF NOT EXISTS picho_mail_abuse_status_time_idx
    ON picho_mail_abuse_reports(status,created_at DESC);
CREATE INDEX IF NOT EXISTS picho_mail_abuse_tenant_time_idx
    ON picho_mail_abuse_reports(tenant_id,created_at DESC);

CREATE TABLE IF NOT EXISTS picho_mail_ops_alerts (
    id UUID PRIMARY KEY,
    alert_key TEXT NOT NULL UNIQUE,
    severity TEXT NOT NULL CHECK (severity IN ('warning','critical')),
    title TEXT NOT NULL,
    details TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','acknowledged','resolved')),
    notification_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (notification_status IN ('pending','processing','sent','dead','cancelled')),
    notification_attempts INTEGER NOT NULL DEFAULT 0 CHECK (notification_attempts >= 0),
    notification_available_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    notification_locked_at TIMESTAMPTZ,
    last_error_code TEXT,
    occurrence_count BIGINT NOT NULL DEFAULT 1 CHECK (occurrence_count > 0),
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    acknowledged_by TEXT,
    acknowledged_at TIMESTAMPTZ,
    notification_retried_by TEXT,
    notification_retried_at TIMESTAMPTZ,
    resolved_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK ((status='acknowledged' AND acknowledged_at IS NOT NULL AND acknowledged_by IS NOT NULL) OR (status<>'acknowledged' AND acknowledged_at IS NULL AND acknowledged_by IS NULL)),
    CHECK ((notification_status='processing') = (notification_locked_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS picho_mail_ops_alerts_notify_idx
    ON picho_mail_ops_alerts(notification_available_at,created_at)
    WHERE notification_status IN ('pending','processing');
CREATE INDEX IF NOT EXISTS picho_mail_ops_alerts_status_idx
    ON picho_mail_ops_alerts(status,last_seen_at DESC);
