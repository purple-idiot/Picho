-- PH-12: persistent server-side authentication sessions.
CREATE TABLE picho_auth_sessions (
    session_hash CHAR(64) PRIMARY KEY,
    subject TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('operator', 'customer')),
    tenant_id UUID NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ NULL,
    revoke_reason TEXT NULL,
    CHECK (expires_at > created_at),
    CHECK ((revoked_at IS NULL AND revoke_reason IS NULL)
        OR (revoked_at IS NOT NULL AND revoke_reason IS NOT NULL)),
    CHECK ((role = 'customer' AND tenant_id IS NOT NULL)
        OR (role = 'operator' AND tenant_id IS NULL))
);

CREATE INDEX picho_auth_sessions_subject_idx
    ON picho_auth_sessions (role, subject, created_at DESC);

CREATE INDEX picho_auth_sessions_expiry_idx
    ON picho_auth_sessions (expires_at)
    WHERE revoked_at IS NULL;
