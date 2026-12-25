-- PH-10.2: require verified email before issuing customer sessions.
ALTER TABLE picho_customers
    ADD COLUMN IF NOT EXISTS email_verified_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS picho_customer_email_verification_tokens (
    id UUID PRIMARY KEY,
    customer_id UUID NOT NULL REFERENCES picho_customers(id) ON DELETE CASCADE,
    token_hash CHAR(64) NOT NULL UNIQUE,
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS picho_customer_email_verification_customer_idx
    ON picho_customer_email_verification_tokens (customer_id, created_at DESC);
CREATE INDEX IF NOT EXISTS picho_customer_email_verification_expiry_idx
    ON picho_customer_email_verification_tokens (expires_at)
    WHERE consumed_at IS NULL;
