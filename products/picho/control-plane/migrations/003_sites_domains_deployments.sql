DO $$ BEGIN
    CREATE TYPE picho.site_status AS ENUM ('active', 'suspended', 'archived');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

DO $$ BEGIN
    CREATE TYPE picho.deployment_status AS ENUM (
        'requested', 'validated', 'queued', 'building', 'ready_to_publish',
        'publishing', 'active', 'failed', 'rolled_back'
    );
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

CREATE TABLE IF NOT EXISTS picho.sites (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id UUID NOT NULL REFERENCES picho.customers(id) ON DELETE RESTRICT,
    hosting_service_id UUID NOT NULL,
    name TEXT NOT NULL CHECK (length(trim(name)) BETWEEN 2 AND 160),
    slug TEXT NOT NULL CHECK (slug ~ '^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$'),
    status picho.site_status NOT NULL DEFAULT 'active',
    created_by UUID REFERENCES picho.users(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (id, customer_id),
    UNIQUE (customer_id, slug),
    FOREIGN KEY (hosting_service_id, customer_id)
        REFERENCES picho.hosting_services(id, customer_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS sites_customer_created_idx
    ON picho.sites(customer_id, created_at DESC);

ALTER TABLE picho.domains
    ADD CONSTRAINT domains_id_customer_uq UNIQUE (id, customer_id);

CREATE TABLE IF NOT EXISTS picho.domain_verification_challenges (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    domain_id UUID NOT NULL,
    customer_id UUID NOT NULL,
    txt_name TEXT NOT NULL,
    token_sha256 CHAR(64) NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    verified_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (domain_id, customer_id)
        REFERENCES picho.domains(id, customer_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS domain_challenges_lookup_idx
    ON picho.domain_verification_challenges(domain_id, expires_at DESC)
    WHERE verified_at IS NULL;

CREATE TABLE IF NOT EXISTS picho.deployments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id UUID NOT NULL REFERENCES picho.customers(id) ON DELETE RESTRICT,
    site_id UUID NOT NULL,
    domain_id UUID,
    artifact_sha256 CHAR(64) NOT NULL CHECK (artifact_sha256 ~ '^[a-f0-9]{64}$'),
    artifact_size_bytes BIGINT NOT NULL CHECK (artifact_size_bytes > 0),
    status picho.deployment_status NOT NULL DEFAULT 'requested',
    idempotency_key TEXT NOT NULL CHECK (length(idempotency_key) BETWEEN 8 AND 128),
    request_fingerprint CHAR(64) NOT NULL CHECK (request_fingerprint ~ '^[a-f0-9]{64}$'),
    requested_by UUID REFERENCES picho.users(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (id, customer_id),
    UNIQUE (customer_id, idempotency_key),
    FOREIGN KEY (site_id, customer_id)
        REFERENCES picho.sites(id, customer_id) ON DELETE RESTRICT,
    FOREIGN KEY (domain_id, customer_id)
        REFERENCES picho.domains(id, customer_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS deployments_customer_created_idx
    ON picho.deployments(customer_id, created_at DESC);
CREATE INDEX IF NOT EXISTS deployments_site_created_idx
    ON picho.deployments(site_id, created_at DESC);

INSERT INTO picho.schema_migrations(version)
VALUES ('003_sites_domains_deployments')
ON CONFLICT (version) DO NOTHING;
