-- PH-MAIL-02: tenant-scoped mail domains, mailboxes, aliases and audit history.
CREATE TABLE IF NOT EXISTS picho_mail_domains (
 id UUID PRIMARY KEY, tenant_id UUID NOT NULL REFERENCES picho_tenants(id) ON DELETE CASCADE,
 domain_name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','verified','active','suspended')),
 created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
 UNIQUE(tenant_id,domain_name), UNIQUE(id,tenant_id), CHECK(domain_name=LOWER(domain_name)),
 CHECK(domain_name ~ '^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$')
);
CREATE UNIQUE INDEX IF NOT EXISTS picho_mail_domains_active_name_uq ON picho_mail_domains(domain_name) WHERE status IN ('verified','active','suspended');
CREATE INDEX IF NOT EXISTS picho_mail_domains_tenant_idx ON picho_mail_domains(tenant_id,created_at DESC);
CREATE TABLE IF NOT EXISTS picho_mailboxes (
 id UUID PRIMARY KEY, tenant_id UUID NOT NULL, domain_id UUID NOT NULL, local_part TEXT NOT NULL,
 password_hash TEXT NOT NULL, quota_bytes BIGINT NOT NULL DEFAULT 1073741824 CHECK(quota_bytes BETWEEN 10485760 AND 1099511627776),
 status TEXT NOT NULL DEFAULT 'provisioning' CHECK(status IN ('provisioning','active','suspending','suspended','reactivating','deleting','deleted')),
 created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
 UNIQUE(domain_id,local_part), UNIQUE(id,tenant_id),
 FOREIGN KEY(domain_id,tenant_id) REFERENCES picho_mail_domains(id,tenant_id) ON DELETE CASCADE,
 CHECK(local_part=LOWER(local_part)), CHECK(local_part ~ '^[a-z0-9][a-z0-9._+-]{0,63}$')
);
CREATE INDEX IF NOT EXISTS picho_mailboxes_tenant_idx ON picho_mailboxes(tenant_id,created_at DESC);
CREATE TABLE IF NOT EXISTS picho_mail_aliases (
 id UUID PRIMARY KEY, tenant_id UUID NOT NULL, domain_id UUID NOT NULL, local_part TEXT NOT NULL,
 destination TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','suspended')),
 created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), UNIQUE(domain_id,local_part),
 FOREIGN KEY(domain_id,tenant_id) REFERENCES picho_mail_domains(id,tenant_id) ON DELETE CASCADE,
 CHECK(local_part=LOWER(local_part)), CHECK(local_part ~ '^[a-z0-9][a-z0-9._+-]{0,63}$'),
 CHECK(destination=LOWER(destination)), CHECK(destination ~ '^[^@[:space:]]+@[^@[:space:]]+$')
);
CREATE TABLE IF NOT EXISTS picho_mail_audit_events (
 id UUID PRIMARY KEY, tenant_id UUID NOT NULL REFERENCES picho_tenants(id) ON DELETE CASCADE,
 actor_identifier TEXT NOT NULL,
 action TEXT NOT NULL CHECK(action IN ('domain_created','mailbox_created','mailbox_password_changed','mailbox_quota_changed','mailbox_suspended','mailbox_reactivated','mailbox_deleted','alias_created')),
 resource_id UUID NOT NULL, metadata JSONB NOT NULL DEFAULT '{}'::jsonb CHECK(jsonb_typeof(metadata)='object'),
 occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS picho_mail_audit_tenant_time_idx ON picho_mail_audit_events(tenant_id,occurred_at DESC);
