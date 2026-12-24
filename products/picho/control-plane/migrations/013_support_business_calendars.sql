-- PH-10.3.4.2: business calendars for timezone-aware SLA deadlines.
CREATE TABLE IF NOT EXISTS picho_support_business_calendars (
    id UUID PRIMARY KEY,
    tenant_id UUID REFERENCES picho_tenants(id) ON DELETE CASCADE,
    name TEXT NOT NULL CHECK (char_length(name) BETWEEN 2 AND 100),
    timezone TEXT NOT NULL CHECK (char_length(timezone) BETWEEN 1 AND 100),
    is_default BOOLEAN NOT NULL DEFAULT FALSE,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX IF NOT EXISTS picho_support_calendar_global_default_uidx
    ON picho_support_business_calendars (is_default)
    WHERE tenant_id IS NULL AND is_default = TRUE;
CREATE UNIQUE INDEX IF NOT EXISTS picho_support_calendar_tenant_default_uidx
    ON picho_support_business_calendars (tenant_id)
    WHERE tenant_id IS NOT NULL AND is_default = TRUE;
CREATE INDEX IF NOT EXISTS picho_support_calendar_tenant_enabled_idx
    ON picho_support_business_calendars (tenant_id, enabled);

-- Multiple intervals per weekday allow lunch breaks and split shifts.
CREATE TABLE IF NOT EXISTS picho_support_business_hours (
    id UUID PRIMARY KEY,
    calendar_id UUID NOT NULL REFERENCES picho_support_business_calendars(id) ON DELETE CASCADE,
    weekday SMALLINT NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    opens_at TIME NOT NULL,
    closes_at TIME NOT NULL,
    CHECK (opens_at < closes_at),
    UNIQUE (calendar_id, weekday, opens_at)
);
CREATE INDEX IF NOT EXISTS picho_support_business_hours_calendar_day_idx
    ON picho_support_business_hours (calendar_id, weekday, opens_at);

CREATE TABLE IF NOT EXISTS picho_support_business_holidays (
    id UUID PRIMARY KEY,
    calendar_id UUID NOT NULL REFERENCES picho_support_business_calendars(id) ON DELETE CASCADE,
    holiday_date DATE NOT NULL,
    name TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 120),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (calendar_id, holiday_date)
);

ALTER TABLE picho_support_sla_policies
    ADD COLUMN IF NOT EXISTS business_calendar_id UUID
    REFERENCES picho_support_business_calendars(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS picho_support_sla_policy_calendar_idx
    ON picho_support_sla_policies (business_calendar_id)
    WHERE business_calendar_id IS NOT NULL;
