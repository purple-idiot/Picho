CREATE TABLE IF NOT EXISTS picho.artifacts (
    customer_id UUID NOT NULL REFERENCES picho.customers(id) ON DELETE RESTRICT,
    sha256 CHAR(64) NOT NULL CHECK (sha256 ~ '^[a-f0-9]{64}$'),
    size_bytes BIGINT NOT NULL CHECK (size_bytes > 0 AND size_bytes <= 104857600),
    storage_key TEXT NOT NULL,
    validation_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (validation_status IN ('pending','validating','validated','rejected')),
    validation_error TEXT,
    uploaded_by UUID REFERENCES picho.users(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    validated_at TIMESTAMPTZ,
    locked_at TIMESTAMPTZ,
    worker_id TEXT,
    PRIMARY KEY (customer_id, sha256),
    UNIQUE (storage_key)
);

CREATE INDEX IF NOT EXISTS artifacts_worker_queue_idx
    ON picho.artifacts(validation_status, locked_at, created_at)
    WHERE validation_status IN ('pending','validating');

ALTER TABLE picho.deployments
    ADD CONSTRAINT deployments_customer_artifact_fk
    FOREIGN KEY (customer_id, artifact_sha256)
    REFERENCES picho.artifacts(customer_id, sha256) ON DELETE RESTRICT;
