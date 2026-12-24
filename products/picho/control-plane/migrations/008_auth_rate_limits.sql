-- PH-10: persistent, privacy-preserving authentication rate limits.
CREATE TABLE IF NOT EXISTS picho_auth_rate_limits (
    scope TEXT NOT NULL CHECK (char_length(scope) BETWEEN 1 AND 64),
    key_hash CHAR(64) NOT NULL,
    window_started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    attempts INTEGER NOT NULL CHECK (attempts > 0),
    PRIMARY KEY (scope, key_hash)
);
CREATE INDEX IF NOT EXISTS picho_auth_rate_limits_window_idx
    ON picho_auth_rate_limits (window_started_at);
