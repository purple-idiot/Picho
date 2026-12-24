-- PH-10.3.2: durable, retryable support-ticket email notifications.
CREATE TABLE IF NOT EXISTS picho_notification_outbox (
    id UUID PRIMARY KEY,
    event_key TEXT NOT NULL UNIQUE,
    ticket_id UUID NOT NULL REFERENCES picho_support_tickets(id) ON DELETE CASCADE,
    recipient_kind TEXT NOT NULL CHECK (recipient_kind IN ('customer','support')),
    recipient_email TEXT,
    event_type TEXT NOT NULL CHECK (event_type IN ('ticket_created','customer_replied','operator_replied')),
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','processing','sent','dead')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    available_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    locked_at TIMESTAMPTZ,
    sent_at TIMESTAMPTZ,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (recipient_kind <> 'customer' OR recipient_email IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS picho_notification_outbox_ready_idx
    ON picho_notification_outbox (available_at, created_at)
    WHERE status IN ('pending','processing');
