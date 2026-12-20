ALTER TABLE picho.deployments
    ADD COLUMN IF NOT EXISTS publish_locked_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS publish_worker_id TEXT,
    ADD COLUMN IF NOT EXISTS published_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS publication_error TEXT;

CREATE INDEX IF NOT EXISTS deployments_publish_queue_idx
    ON picho.deployments(status, publish_locked_at, created_at)
    WHERE status IN ('validated','publishing');
