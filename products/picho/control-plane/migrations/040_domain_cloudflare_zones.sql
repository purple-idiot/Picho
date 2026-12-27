-- PH-DOMAIN-02: persist the dedicated Cloudflare zone assignment for NS domains.
-- Metadata-only migration; no Cloudflare calls or customer DNS mutations.
ALTER TABLE picho_domain_connections
    ADD COLUMN IF NOT EXISTS provider_name TEXT,
    ADD COLUMN IF NOT EXISTS provider_zone_id TEXT,
    ADD COLUMN IF NOT EXISTS nameservers JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS provisioned_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS provisioning_error TEXT,
    ADD COLUMN IF NOT EXISTS provisioning_attempts INTEGER NOT NULL DEFAULT 0;

CREATE UNIQUE INDEX IF NOT EXISTS picho_domain_connections_provider_zone_uidx
    ON picho_domain_connections (provider_name, provider_zone_id)
    WHERE provider_zone_id IS NOT NULL;

ALTER TABLE picho_domain_connections
    ADD CONSTRAINT picho_domain_connections_nameservers_array_ck
    CHECK (jsonb_typeof(nameservers) = 'array');

ALTER TABLE picho_domain_connections
    ADD CONSTRAINT picho_domain_connections_provisioning_attempts_ck
    CHECK (provisioning_attempts >= 0);
