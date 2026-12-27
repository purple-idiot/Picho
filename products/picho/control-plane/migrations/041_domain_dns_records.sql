-- PH-DOMAIN-03: track only DNS records successfully created by Picho.
-- Existing customer records that are merely reused are intentionally not inserted.
CREATE TABLE IF NOT EXISTS picho_domain_dns_records (
    id UUID PRIMARY KEY,
    domain_connection_id UUID NOT NULL REFERENCES picho_domain_connections(id) ON DELETE CASCADE,
    provider_name TEXT NOT NULL,
    provider_record_id TEXT NOT NULL,
    record_type TEXT NOT NULL CHECK (record_type IN ('A','AAAA','CNAME','MX','TXT','SRV')),
    record_name TEXT NOT NULL,
    record_content TEXT,
    record_data JSONB,
    ttl INTEGER NOT NULL DEFAULT 1 CHECK (ttl = 1 OR ttl BETWEEN 60 AND 86400),
    proxied BOOLEAN NOT NULL DEFAULT FALSE,
    priority INTEGER,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (provider_name, provider_record_id),
    CHECK (record_type <> 'SRV' OR jsonb_typeof(record_data) = 'object')
);
CREATE INDEX IF NOT EXISTS picho_domain_dns_records_connection_idx
    ON picho_domain_dns_records (domain_connection_id, record_name, record_type);
