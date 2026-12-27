-- PH-DOMAIN-09: persist Brevo sender-domain registration and audit history.
-- Schema-only: no Brevo API calls, DNS changes, or existing customer-row updates.
CREATE TABLE IF NOT EXISTS picho_brevo_sender_domains (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES picho_tenants(id) ON DELETE CASCADE,
    mail_domain_id UUID NOT NULL REFERENCES picho_mail_domains(id) ON DELETE CASCADE,
    domain_connection_id UUID NOT NULL REFERENCES picho_domain_connections(id) ON DELETE CASCADE,
    brevo_domain_id TEXT,
    provider_domain_name TEXT NOT NULL,
    verified BOOLEAN NOT NULL DEFAULT FALSE,
    authenticated BOOLEAN NOT NULL DEFAULT FALSE,
    registration_status TEXT NOT NULL CHECK (registration_status IN ('registered','failed')),
    dns_publication_status TEXT NOT NULL CHECK (dns_publication_status IN ('instructions_required','prepared','conflict','unavailable')),
    dns_records JSONB NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(dns_records) = 'object'),
    created_by TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (mail_domain_id),
    UNIQUE (domain_connection_id),
    UNIQUE (brevo_domain_id)
);
CREATE INDEX IF NOT EXISTS picho_brevo_sender_domains_tenant_idx
    ON picho_brevo_sender_domains (tenant_id, created_at DESC);

CREATE TABLE IF NOT EXISTS picho_brevo_sender_domain_events (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES picho_tenants(id) ON DELETE CASCADE,
    sender_domain_id UUID NOT NULL REFERENCES picho_brevo_sender_domains(id) ON DELETE CASCADE,
    action TEXT NOT NULL CHECK (action IN ('registration_prepared','status_refreshed')),
    outcome TEXT NOT NULL CHECK (outcome IN ('instructions_required','prepared','conflict','succeeded')),
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(metadata) = 'object'),
    actor_identifier TEXT NOT NULL,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS picho_brevo_sender_domain_events_tenant_idx
    ON picho_brevo_sender_domain_events (tenant_id, sender_domain_id, occurred_at DESC);
