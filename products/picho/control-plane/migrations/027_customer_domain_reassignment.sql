-- PH-11: audit customer domain reassignment between tenant-owned websites.
ALTER TABLE picho_domain_audit
    DROP CONSTRAINT IF EXISTS picho_domain_audit_action_check;

ALTER TABLE picho_domain_audit
    ADD CONSTRAINT picho_domain_audit_action_check
    CHECK (action IN (
        'verification_token_regenerated',
        'pending_domain_deleted',
        'operator_domain_deleted',
        'customer_domain_disabled',
        'disabled_domain_deleted',
        'customer_domain_reassigned'
    ));
