-- Allow customers to register and verify domains before creating a website.
-- Existing tenant/site associations are preserved; only the NOT NULL restriction is relaxed.
ALTER TABLE picho_domains
    ALTER COLUMN site_id DROP NOT NULL;
