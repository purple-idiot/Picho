-- PH-12: persist tenant hosting plan assignments and publish the initial shared plan.
CREATE TABLE IF NOT EXISTS picho_hosting_plans (
    slug TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    hosting_mode TEXT NOT NULL CHECK (hosting_mode IN ('shared', 'dedicated')),
    cpu_millicores INTEGER NOT NULL CHECK (cpu_millicores > 0),
    memory_mb INTEGER NOT NULL CHECK (memory_mb > 0),
    storage_gb INTEGER NOT NULL CHECK (storage_gb > 0),
    bandwidth_gb INTEGER NOT NULL CHECK (bandwidth_gb > 0),
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
INSERT INTO picho_hosting_plans
    (slug, name, hosting_mode, cpu_millicores, memory_mb, storage_gb, bandwidth_gb)
VALUES
    ('picho-test-shared', 'Picho Test Shared Hosting', 'shared', 500, 512, 1, 100)
ON CONFLICT (slug) DO UPDATE SET
    name = EXCLUDED.name,
    hosting_mode = EXCLUDED.hosting_mode,
    cpu_millicores = EXCLUDED.cpu_millicores,
    memory_mb = EXCLUDED.memory_mb,
    storage_gb = EXCLUDED.storage_gb,
    bandwidth_gb = EXCLUDED.bandwidth_gb;
ALTER TABLE picho_tenants
    ADD COLUMN IF NOT EXISTS hosting_plan_slug TEXT
    REFERENCES picho_hosting_plans(slug);
UPDATE picho_tenants
   SET hosting_plan_slug = 'picho-test-shared'
 WHERE hosting_plan_slug IS NULL;
ALTER TABLE picho_tenants
    ALTER COLUMN hosting_plan_slug SET DEFAULT 'picho-test-shared',
    ALTER COLUMN hosting_plan_slug SET NOT NULL;
