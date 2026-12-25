-- PH-12: durable customer account-state lifecycle and audit history.
ALTER TABLE picho_customers
    ADD COLUMN account_status TEXT NOT NULL DEFAULT 'active'
        CHECK (account_status IN ('active', 'suspended', 'closed')),
    ADD COLUMN suspended_at TIMESTAMPTZ,
    ADD COLUMN closed_at TIMESTAMPTZ,
    ADD COLUMN account_status_updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ADD COLUMN account_status_updated_by TEXT,
    ADD COLUMN account_status_reason TEXT,
    ADD CONSTRAINT picho_customers_account_state_consistency CHECK (
        (account_status = 'active' AND suspended_at IS NULL AND closed_at IS NULL)
        OR (account_status = 'suspended' AND suspended_at IS NOT NULL AND closed_at IS NULL)
        OR (account_status = 'closed' AND closed_at IS NOT NULL)
    );

CREATE TABLE picho_customer_account_audit (
    id UUID PRIMARY KEY,
    customer_id UUID NOT NULL REFERENCES picho_customers(id) ON DELETE CASCADE,
    previous_status TEXT NOT NULL CHECK (previous_status IN ('active', 'suspended')),
    new_status TEXT NOT NULL CHECK (new_status IN ('active', 'suspended', 'closed')),
    actor TEXT NOT NULL,
    reason TEXT NOT NULL CHECK (char_length(reason) BETWEEN 3 AND 500),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (previous_status <> new_status)
);

CREATE INDEX picho_customer_account_audit_customer_created_idx
    ON picho_customer_account_audit (customer_id, created_at DESC);
