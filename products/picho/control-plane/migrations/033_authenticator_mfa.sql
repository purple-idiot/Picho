-- PH-12: encrypted TOTP credentials, one-time recovery codes and audit trail.
CREATE TABLE picho_auth_mfa (
    id UUID PRIMARY KEY,
    subject TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('operator','customer')),
    secret_encrypted TEXT,
    pending_secret_encrypted TEXT,
    enabled_at TIMESTAMPTZ,
    last_totp_step BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (role,subject),
    CHECK (
        (enabled_at IS NULL AND secret_encrypted IS NULL AND pending_secret_encrypted IS NOT NULL)
        OR
        (enabled_at IS NOT NULL AND secret_encrypted IS NOT NULL AND pending_secret_encrypted IS NULL)
    )
);

CREATE TABLE picho_auth_mfa_recovery_codes (
    id UUID PRIMARY KEY,
    mfa_id UUID NOT NULL REFERENCES picho_auth_mfa(id) ON DELETE CASCADE,
    code_hash CHAR(64) NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    used_at TIMESTAMPTZ
);

CREATE INDEX picho_auth_mfa_recovery_unused_idx
    ON picho_auth_mfa_recovery_codes (mfa_id,created_at)
    WHERE used_at IS NULL;

CREATE TABLE picho_auth_mfa_audit (
    id UUID PRIMARY KEY,
    subject TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('operator','customer')),
    event TEXT NOT NULL CHECK (event IN (
        'enrollment_started','enabled','disabled','recovery_code_used'
    )),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX picho_auth_mfa_audit_identity_idx
    ON picho_auth_mfa_audit (role,subject,created_at DESC);


-- Short-lived one-use login challenges prevent replay of a valid second factor.
CREATE TABLE picho_auth_mfa_challenges (
    id UUID PRIMARY KEY,
    challenge_hash CHAR(64) NOT NULL UNIQUE,
    subject TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('operator','customer')),
    tenant_id UUID,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ,
    CHECK (expires_at > created_at)
);

CREATE INDEX picho_auth_mfa_challenges_expiry_idx
    ON picho_auth_mfa_challenges (expires_at)
    WHERE consumed_at IS NULL;
