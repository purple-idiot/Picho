-- PH-MAIL-04: customer-domain ownership challenge and DNS readiness snapshots.
ALTER TABLE picho_mail_domains
 ADD COLUMN IF NOT EXISTS verification_token TEXT,
 ADD COLUMN IF NOT EXISTS verification_expires_at TIMESTAMPTZ,
 ADD COLUMN IF NOT EXISTS dns_status TEXT NOT NULL DEFAULT 'unchecked'
   CHECK(dns_status IN ('unchecked','pending','verified','degraded')),
 ADD COLUMN IF NOT EXISTS dns_checked_at TIMESTAMPTZ,
 ADD COLUMN IF NOT EXISTS dns_report JSONB NOT NULL DEFAULT '{}'::jsonb
   CHECK(jsonb_typeof(dns_report)='object');
