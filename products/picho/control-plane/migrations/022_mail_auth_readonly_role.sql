-- PH-MAIL-02: least-privilege SQL identity for Dovecot mailbox authentication.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'picho_mail_auth') THEN
        CREATE ROLE picho_mail_auth LOGIN;
    END IF;
END
$$;
ALTER ROLE picho_mail_auth WITH LOGIN PASSWORD :'mail_auth_password';
GRANT CONNECT ON DATABASE picho TO picho_mail_auth;
GRANT USAGE ON SCHEMA public TO picho_mail_auth;
GRANT SELECT (id, tenant_id, domain_id, local_part, password_hash, quota_bytes, status)
    ON picho_mailboxes TO picho_mail_auth;
GRANT SELECT (id, tenant_id, domain_name, status)
    ON picho_mail_domains TO picho_mail_auth;
