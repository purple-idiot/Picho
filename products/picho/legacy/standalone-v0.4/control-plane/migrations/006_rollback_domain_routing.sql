ALTER TABLE picho.deployments
    ADD COLUMN IF NOT EXISTS publication_action TEXT NOT NULL DEFAULT 'publish',
    ADD COLUMN IF NOT EXISTS rollback_target_id UUID;

ALTER TABLE picho.sites
    ADD COLUMN IF NOT EXISTS publish_locked_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS publish_worker_id TEXT;

CREATE INDEX IF NOT EXISTS sites_publish_lease_idx
    ON picho.sites(publish_locked_at)
    WHERE publish_locked_at IS NOT NULL;

DO $$ BEGIN
    ALTER TABLE picho.deployments
        ADD CONSTRAINT deployments_publication_action_check
        CHECK (publication_action IN ('publish','rollback'));
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    ALTER TABLE picho.deployments
        ADD CONSTRAINT deployments_rollback_target_customer_fk
        FOREIGN KEY (rollback_target_id, customer_id)
        REFERENCES picho.deployments(id, customer_id) ON DELETE RESTRICT;
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    ALTER TABLE picho.deployments
        ADD CONSTRAINT deployments_rollback_action_target_check
        CHECK ((publication_action = 'rollback') = (rollback_target_id IS NOT NULL));
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

CREATE INDEX IF NOT EXISTS deployments_rollback_target_idx
    ON picho.deployments(customer_id, site_id, rollback_target_id)
    WHERE rollback_target_id IS NOT NULL;
