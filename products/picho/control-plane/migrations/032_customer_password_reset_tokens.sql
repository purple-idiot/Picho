-- PH-12: one-time, short-lived customer password reset tokens.
CREATE TABLE picho_customer_password_reset_tokens (
    id UUID PRIMARY KEY,
    customer_id UUID NOT NULL REFERENCES picho_customers(id) ON DELETE CASCADE,
    token_hash CHAR(64) NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ,
    CHECK (expires_at > created_at),
    CHECK (consumed_at IS NULL OR consumed_at >= created_at)
);
CREATE INDEX picho_customer_password_reset_customer_idx
    ON picho_customer_password_reset_tokens (customer_id, created_at DESC);
CREATE INDEX picho_customer_password_reset_expiry_idx
    ON picho_customer_password_reset_tokens (expires_at)
    WHERE consumed_at IS NULL;
