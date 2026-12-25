-- PH-11: record customer release rollback in the durable site lifecycle audit.
ALTER TABLE picho_site_audit
    DROP CONSTRAINT IF EXISTS picho_site_audit_action_check;

ALTER TABLE picho_site_audit
    ADD CONSTRAINT picho_site_audit_action_check
    CHECK (action IN (
        'metadata_updated',
        'suspended',
        'reactivated',
        'deleted',
        'release_rolled_back'
    ));
