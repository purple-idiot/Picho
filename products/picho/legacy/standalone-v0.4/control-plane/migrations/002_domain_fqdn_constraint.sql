ALTER TABLE picho.domains
    DROP CONSTRAINT IF EXISTS domains_fqdn_check;

ALTER TABLE picho.domains
    ADD CONSTRAINT domains_fqdn_check
    CHECK (
        fqdn = lower(fqdn)
        AND fqdn ~ '^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$'
    );
