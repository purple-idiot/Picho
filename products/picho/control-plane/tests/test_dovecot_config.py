from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"


class DovecotConfigTests(unittest.TestCase):
    def test_dovecot_requires_tls_and_uses_only_imaps_for_client_access(self):
        config = (DEPLOY / "dovecot" / "dovecot.conf").read_text()
        self.assertIn("ssl = yes", config)
        self.assertIn("ssl_min_protocol = TLSv1.2", config)
        self.assertIn("port = 993", config)
        self.assertIn("disable_plaintext_auth = yes", config)
        self.assertIn("state_dir = /run/dovecot", config)
        self.assertNotIn("port = 143", config)

    def test_dovecot_uses_tenant_scoped_sha512_crypt_database_queries(self):
        sql = (DEPLOY / "dovecot" / "dovecot-sql.conf.ext").read_text()
        self.assertIn("default_pass_scheme = SHA512-CRYPT", sql)
        self.assertIn("user=picho_mail_auth", sql)
        self.assertIn("b.password_hash AS password", sql)
        self.assertIn("d.tenant_id=b.tenant_id", sql)
        self.assertIn("b.status='active'", sql)
        self.assertIn("d.status IN ('verified','active')", sql)
        self.assertIn("b.quota_bytes", sql)

    def test_dovecot_database_role_is_read_only_and_column_scoped(self):
        migration = (ROOT / "control-plane" / "migrations" / "022_mail_auth_readonly_role.sql").read_text()
        self.assertIn("CREATE ROLE picho_mail_auth LOGIN", migration)
        self.assertIn("GRANT SELECT (id, tenant_id, domain_id, local_part, password_hash, quota_bytes, status)", migration)
        self.assertIn("GRANT SELECT (id, tenant_id, domain_name, status)", migration)
        self.assertNotIn("GRANT INSERT", migration)
        self.assertNotIn("GRANT UPDATE", migration)

    def test_dovecot_exposes_internal_lmtp_and_sasl_endpoints(self):
        config = (DEPLOY / "dovecot" / "dovecot.conf").read_text()
        self.assertIn("port = 24", config)
        self.assertIn("unix_listener /run/postfix-auth/auth", config)
        self.assertNotIn("port = 12345", config)
        self.assertIn("listen = *", config)
        self.assertIn("picho_mail_auth_socket:/run/postfix-auth", (DEPLOY / "compose.yaml").read_text())

    def test_compose_dovecot_is_mail_profile_only_and_not_publicly_published(self):
        compose = (DEPLOY / "compose.yaml").read_text()
        block = compose.split("\n  dovecot:\n", 1)[1].split("\n  notification-worker:\n", 1)[0]
        self.assertIn('profiles: ["mail"]', block)
        self.assertIn("picho_mail_vmail:/var/mail/vhosts", block)
        self.assertIn("picho_mail", block)
        self.assertIn("picho_data", block)
        self.assertIn("PICHO_MAIL_AUTH_DB_PASSWORD", block)
        self.assertIn("\n    ports:", block)
        self.assertIn('"${PICHO_MAIL_PUBLIC_BIND:-127.0.0.1}:993:993"', block)
        self.assertIn("PICHO_MAIL_PUBLIC_BIND:-127.0.0.1", block)
        self.assertIn('expose:', block)
        self.assertIn('"993"', block)
        self.assertIn('"24"', block)
