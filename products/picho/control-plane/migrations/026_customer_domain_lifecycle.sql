-- PH-11: customer-controlled verified-domain disable and safe deletion audit.
ALTER TABLE picho_domain_audit
    DROP CONSTRAINT IF EXISTS picho_domain_audit_action_check;

ALTER TABLE picho_domain_audit
    ADD CONSTRAINT picho_domain_audit_action_check
    CHECK (action IN (
        'verification_token_regenerated',
        'pending_domain_deleted',
        'operator_domain_deleted',
        'customer_domain_disabled',
        'disabled_domain_deleted'
    ));
