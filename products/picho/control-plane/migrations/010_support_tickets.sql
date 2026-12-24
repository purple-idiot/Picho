CREATE TABLE IF NOT EXISTS picho_support_tickets (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES picho_tenants(id) ON DELETE CASCADE,
    created_by_email TEXT NOT NULL,
    subject TEXT NOT NULL CHECK (char_length(subject) BETWEEN 5 AND 160),
    category TEXT NOT NULL CHECK (category IN ('website','domain','billing','account','technical','other')),
    priority TEXT NOT NULL DEFAULT 'normal' CHECK (priority IN ('low','normal','high','urgent')),
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','in_progress','waiting_customer','resolved','closed')),
    assigned_to TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_activity_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS picho_support_tickets_tenant_activity_idx
    ON picho_support_tickets (tenant_id, last_activity_at DESC);
CREATE INDEX IF NOT EXISTS picho_support_tickets_status_activity_idx
    ON picho_support_tickets (status, last_activity_at DESC);
CREATE TABLE IF NOT EXISTS picho_support_ticket_replies (
    id UUID PRIMARY KEY,
    ticket_id UUID NOT NULL REFERENCES picho_support_tickets(id) ON DELETE CASCADE,
    author_email TEXT NOT NULL,
    author_role TEXT NOT NULL CHECK (author_role IN ('customer','operator')),
    body TEXT NOT NULL CHECK (char_length(body) BETWEEN 1 AND 10000),
    internal_note BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (NOT internal_note OR author_role = 'operator')
);
CREATE INDEX IF NOT EXISTS picho_support_ticket_replies_ticket_created_idx
    ON picho_support_ticket_replies (ticket_id, created_at ASC);
