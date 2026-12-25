-- PH-10.3.5.1: persistent, tenant-scoped live support conversations.
CREATE TABLE IF NOT EXISTS picho_live_chat_conversations (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES picho_tenants(id) ON DELETE CASCADE,
    customer_email TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open'
        CHECK (status IN ('open','active','waiting_customer','closed')),
    assigned_to TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_activity_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    closed_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS picho_live_chat_one_open_per_tenant_idx
    ON picho_live_chat_conversations (tenant_id) WHERE status <> 'closed';
CREATE INDEX IF NOT EXISTS picho_live_chat_queue_idx
    ON picho_live_chat_conversations (status, last_activity_at DESC);
CREATE TABLE IF NOT EXISTS picho_live_chat_messages (
    id UUID PRIMARY KEY,
    sequence_id BIGSERIAL UNIQUE NOT NULL,
    conversation_id UUID NOT NULL REFERENCES picho_live_chat_conversations(id) ON DELETE CASCADE,
    author_email TEXT NOT NULL,
    author_role TEXT NOT NULL CHECK (author_role IN ('customer','operator')),
    body TEXT NOT NULL CHECK (char_length(body) BETWEEN 1 AND 4000),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS picho_live_chat_messages_conversation_sequence_idx
    ON picho_live_chat_messages (conversation_id, sequence_id);
CREATE TABLE IF NOT EXISTS picho_live_chat_socket_tickets (
    token_hash CHAR(64) PRIMARY KEY,
    conversation_id UUID NOT NULL REFERENCES picho_live_chat_conversations(id) ON DELETE CASCADE,
    principal_email TEXT NOT NULL,
    principal_role TEXT NOT NULL CHECK (principal_role IN ('customer','operator')),
    tenant_id UUID REFERENCES picho_tenants(id) ON DELETE CASCADE,
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK ((principal_role = 'customer' AND tenant_id IS NOT NULL)
        OR (principal_role = 'operator' AND tenant_id IS NULL))
);
CREATE INDEX IF NOT EXISTS picho_live_chat_socket_tickets_expiry_idx
    ON picho_live_chat_socket_tickets (expires_at) WHERE consumed_at IS NULL;
