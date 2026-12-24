-- PH-05: customer identities, tenant ownership and website project records.
CREATE TABLE IF NOT EXISTS picho_customers (
    id UUID PRIMARY KEY,
    email TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS picho_customers_email_lower_uq
    ON picho_customers (LOWER(email));

CREATE TABLE IF NOT EXISTS picho_tenants (
    id UUID PRIMARY KEY,
    name TEXT NOT NULL CHECK (char_length(name) BETWEEN 2 AND 100),
    slug TEXT NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS picho_tenant_memberships (
    tenant_id UUID NOT NULL REFERENCES picho_tenants(id) ON DELETE CASCADE,
    customer_id UUID NOT NULL REFERENCES picho_customers(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('owner', 'admin', 'member')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, customer_id)
);
CREATE INDEX IF NOT EXISTS picho_memberships_customer_idx
    ON picho_tenant_memberships (customer_id);

CREATE TABLE IF NOT EXISTS picho_sites (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES picho_tenants(id) ON DELETE CASCADE,
    name TEXT NOT NULL CHECK (char_length(name) BETWEEN 2 AND 100),
    slug TEXT NOT NULL CHECK (slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'),
    plan TEXT NOT NULL CHECK (plan IN ('shared', 'dedicated')),
    status TEXT NOT NULL DEFAULT 'created' CHECK (status IN ('created', 'pending', 'active', 'suspended')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, slug)
);
CREATE INDEX IF NOT EXISTS picho_sites_tenant_created_idx
    ON picho_sites (tenant_id, created_at DESC);
