-- PH-MAIL-07: align the domain status constraint with the durable deletion lifecycle.
-- This changes only the allowed status values; no existing customer rows are rewritten.
ALTER TABLE picho_mail_domains
    DROP CONSTRAINT IF EXISTS picho_mail_domains_status_check;

ALTER TABLE picho_mail_domains
    ADD CONSTRAINT picho_mail_domains_status_check
    CHECK (status IN ('pending', 'verified', 'active', 'suspended', 'deleting', 'deleted'));
