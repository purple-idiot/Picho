-- PH-DOMAIN-04: persist the result of repeatable, read-only activation checks.
ALTER TABLE picho_domain_connections
    ADD COLUMN IF NOT EXISTS activation_checked_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS activation_error TEXT,
    ADD COLUMN IF NOT EXISTS activation_attempts INTEGER NOT NULL DEFAULT 0;

ALTER TABLE picho_domain_connections
    ADD CONSTRAINT picho_domain_connections_activation_attempts_ck
    CHECK (activation_attempts >= 0);
