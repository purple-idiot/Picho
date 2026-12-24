ALTER TABLE picho.deployments
    ADD COLUMN IF NOT EXISTS health_check_status TEXT NOT NULL DEFAULT 'not_run',
    ADD COLUMN IF NOT EXISTS health_checked_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS health_http_status INTEGER,
    ADD COLUMN IF NOT EXISTS health_duration_ms INTEGER,
    ADD COLUMN IF NOT EXISTS health_error TEXT;

DO $$ BEGIN
    ALTER TABLE picho.deployments
        ADD CONSTRAINT deployments_health_check_status_check
        CHECK (health_check_status IN ('not_run','healthy','failed'));
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    ALTER TABLE picho.deployments
        ADD CONSTRAINT deployments_health_http_status_check
        CHECK (health_http_status IS NULL OR health_http_status BETWEEN 100 AND 599);
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    ALTER TABLE picho.deployments
        ADD CONSTRAINT deployments_health_duration_check
        CHECK (health_duration_ms IS NULL OR health_duration_ms >= 0);
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

CREATE INDEX IF NOT EXISTS deployments_health_status_idx
    ON picho.deployments(customer_id, site_id, health_check_status, health_checked_at DESC);
