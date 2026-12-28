-- PH-DOMAIN-12: align persisted diagnostic status values with the evaluator.
-- Existing snapshots are retained; only the allowed status set is expanded.
ALTER TABLE picho_domain_dns_diagnostics
    DROP CONSTRAINT IF EXISTS picho_domain_dns_diagnostics_overall_status_check;

ALTER TABLE picho_domain_dns_diagnostics
    ADD CONSTRAINT picho_domain_dns_diagnostics_overall_status_check
    CHECK (overall_status IN ('healthy','degraded','conflict','unavailable','incomplete'));
