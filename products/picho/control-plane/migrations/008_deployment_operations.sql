-- PH-04.9: explicit cancellation and immutable retry lineage.
ALTER TYPE picho.deployment_status ADD VALUE IF NOT EXISTS 'cancelled';

ALTER TABLE picho.deployments
    ADD COLUMN IF NOT EXISTS retry_of_deployment_id UUID;

DO $$ BEGIN
    ALTER TABLE picho.deployments
        ADD CONSTRAINT deployments_retry_of_customer_fk
        FOREIGN KEY (retry_of_deployment_id, customer_id)
        REFERENCES picho.deployments(id, customer_id) ON DELETE RESTRICT;
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

CREATE INDEX IF NOT EXISTS deployments_retry_lineage_idx
    ON picho.deployments(customer_id, retry_of_deployment_id)
    WHERE retry_of_deployment_id IS NOT NULL;
