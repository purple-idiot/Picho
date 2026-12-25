-- PH-12: retain the public UUID identifier for session inventory and per-device revocation.
-- Existing rows remain NULL and are reported as legacy sessions; they can still be cleared with logout-all.
ALTER TABLE picho_auth_sessions
    ADD COLUMN session_id UUID,
    ADD COLUMN user_agent TEXT CHECK (user_agent IS NULL OR char_length(user_agent) <= 512);

CREATE UNIQUE INDEX picho_auth_sessions_session_id_idx
    ON picho_auth_sessions (session_id)
    WHERE session_id IS NOT NULL;
