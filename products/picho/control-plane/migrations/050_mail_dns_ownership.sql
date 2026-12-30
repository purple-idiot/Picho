-- Record ownership for DNS entries published by the Picho mail baseline.
ALTER TABLE picho_mail_domains
    ADD COLUMN IF NOT EXISTS dns_publication_records JSONB NOT NULL DEFAULT '[]'::jsonb
    CHECK (jsonb_typeof(dns_publication_records) = 'array');
