CREATE SCHEMA IF NOT EXISTS picho;
CREATE TABLE IF NOT EXISTS picho.schema_migrations (version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now());
DO $$ BEGIN CREATE TYPE picho.customer_status AS ENUM ('active','suspended','closed'); EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN CREATE TYPE picho.member_role AS ENUM ('owner','admin','billing','developer','viewer'); EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN CREATE TYPE picho.hosting_mode AS ENUM ('shared','dedicated'); EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN CREATE TYPE picho.node_status AS ENUM ('provisioning','ready','draining','offline','maintenance'); EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN CREATE TYPE picho.service_status AS ENUM ('pending','active','suspended','failed','terminated'); EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN CREATE TYPE picho.isolation_level AS ENUM ('container','vm','dedicated_vps'); EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN CREATE TYPE picho.domain_status AS ENUM ('pending_verification','verified','active','suspended','failed'); EXCEPTION WHEN duplicate_object THEN NULL; END $$;
CREATE TABLE IF NOT EXISTS picho.customers (
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(), name TEXT NOT NULL CHECK(length(trim(name)) BETWEEN 2 AND 160),
 slug TEXT NOT NULL UNIQUE CHECK(slug ~ '^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$'),
 status picho.customer_status NOT NULL DEFAULT 'active', created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS picho.users (
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(), email TEXT NOT NULL CHECK(email = lower(email) AND length(email) <= 320),
 password_hash TEXT NOT NULL, display_name TEXT NOT NULL CHECK(length(trim(display_name)) BETWEEN 1 AND 160),
 is_platform_admin BOOLEAN NOT NULL DEFAULT FALSE, is_active BOOLEAN NOT NULL DEFAULT TRUE,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS users_email_lower_uq ON picho.users(lower(email));
CREATE TABLE IF NOT EXISTS picho.customer_memberships (
 customer_id UUID NOT NULL REFERENCES picho.customers(id) ON DELETE CASCADE,
 user_id UUID NOT NULL REFERENCES picho.users(id) ON DELETE CASCADE,
 role picho.member_role NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY(customer_id,user_id)
);
CREATE INDEX IF NOT EXISTS memberships_user_idx ON picho.customer_memberships(user_id);
CREATE TABLE IF NOT EXISTS picho.hosting_plans (
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(), slug TEXT NOT NULL UNIQUE CHECK(slug ~ '^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$'),
 name TEXT NOT NULL, mode picho.hosting_mode NOT NULL, cpu_millicores INTEGER NOT NULL CHECK(cpu_millicores > 0),
 memory_mb INTEGER NOT NULL CHECK(memory_mb > 0), storage_mb BIGINT NOT NULL CHECK(storage_mb > 0),
 bandwidth_gb BIGINT NOT NULL CHECK(bandwidth_gb >= 0), is_active BOOLEAN NOT NULL DEFAULT TRUE,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS picho.server_nodes (
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(), name TEXT NOT NULL UNIQUE, provider TEXT NOT NULL, region TEXT NOT NULL,
 architecture TEXT NOT NULL CHECK(architecture IN ('amd64','arm64')), status picho.node_status NOT NULL DEFAULT 'provisioning',
 total_cpu_millicores INTEGER NOT NULL CHECK(total_cpu_millicores > 0), total_memory_mb INTEGER NOT NULL CHECK(total_memory_mb > 0),
 total_storage_mb BIGINT NOT NULL CHECK(total_storage_mb > 0), created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS picho.hosting_services (
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(), customer_id UUID NOT NULL REFERENCES picho.customers(id) ON DELETE RESTRICT,
 plan_id UUID NOT NULL REFERENCES picho.hosting_plans(id) ON DELETE RESTRICT,
 server_node_id UUID REFERENCES picho.server_nodes(id) ON DELETE RESTRICT, name TEXT NOT NULL,
 status picho.service_status NOT NULL DEFAULT 'pending', isolation picho.isolation_level NOT NULL,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 UNIQUE(id,customer_id), UNIQUE(customer_id,name)
);
CREATE INDEX IF NOT EXISTS hosting_services_node_status_idx ON picho.hosting_services(server_node_id,status);
CREATE TABLE IF NOT EXISTS picho.domains (
 id UUID PRIMARY KEY DEFAULT gen_random_uuid(), customer_id UUID NOT NULL REFERENCES picho.customers(id) ON DELETE RESTRICT,
 hosting_service_id UUID, fqdn TEXT NOT NULL UNIQUE CHECK(fqdn = lower(fqdn) AND fqdn ~ '^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$'),
 status picho.domain_status NOT NULL DEFAULT 'pending_verification', verified_at TIMESTAMPTZ, tls_issued_at TIMESTAMPTZ,
 created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 FOREIGN KEY(hosting_service_id,customer_id) REFERENCES picho.hosting_services(id,customer_id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS domains_customer_idx ON picho.domains(customer_id);
CREATE TABLE IF NOT EXISTS picho.audit_events (
 id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY, customer_id UUID REFERENCES picho.customers(id) ON DELETE SET NULL,
 actor_user_id UUID REFERENCES picho.users(id) ON DELETE SET NULL, action TEXT NOT NULL CHECK(length(action) BETWEEN 1 AND 120),
 resource_type TEXT NOT NULL CHECK(length(resource_type) BETWEEN 1 AND 80), resource_id TEXT,
 details JSONB NOT NULL DEFAULT '{}'::jsonb, occurred_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS audit_customer_time_idx ON picho.audit_events(customer_id,occurred_at DESC);
CREATE INDEX IF NOT EXISTS audit_actor_time_idx ON picho.audit_events(actor_user_id,occurred_at DESC);
INSERT INTO picho.schema_migrations(version) VALUES('001_control_plane_core') ON CONFLICT(version) DO NOTHING;
