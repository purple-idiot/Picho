-- PH-MAIL-03: durable, tenant-scoped mail provisioning outbox.
CREATE TABLE IF NOT EXISTS picho_mail_provisioning_jobs (
 id UUID PRIMARY KEY,
 tenant_id UUID NOT NULL REFERENCES picho_tenants(id) ON DELETE CASCADE,
 action TEXT NOT NULL CHECK(action IN ('mailbox_create','mailbox_password_change','mailbox_quota_change','mailbox_suspend','mailbox_reactivate','mailbox_delete','alias_create')),
 resource_id UUID NOT NULL,
 idempotency_key TEXT NOT NULL UNIQUE,
 payload JSONB NOT NULL CHECK(jsonb_typeof(payload)='object'),
 status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','processing','succeeded','dead')),
 attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts>=0),
 available_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
 lease_owner TEXT,
 lease_expires_at TIMESTAMPTZ,
 last_error_code TEXT,
 created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
 updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
 completed_at TIMESTAMPTZ,
 CHECK ((status='processing') = (lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS picho_mail_jobs_ready_idx
 ON picho_mail_provisioning_jobs(available_at,created_at)
 WHERE status IN ('pending','processing');
CREATE INDEX IF NOT EXISTS picho_mail_jobs_tenant_idx
 ON picho_mail_provisioning_jobs(tenant_id,created_at DESC);
