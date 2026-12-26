"""Static safety and wiring checks for the isolated Postfix milestone."""
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[2]
POSTFIX = ROOT / "deploy" / "postfix"
COMPOSE = (ROOT / "deploy" / "compose.yaml").read_text(encoding="utf-8")


class PostfixConfigurationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main = (POSTFIX / "main.cf").read_text(encoding="utf-8")
        cls.master = (POSTFIX / "master.cf").read_text(encoding="utf-8")
        cls.entrypoint = (POSTFIX / "picho-entrypoint.sh").read_text(encoding="utf-8")

    def test_smtp_listener_does_not_enable_sasl(self):
        self.assertIn("smtp       inet  n       -       n       -       -       smtpd", self.master)
        self.assertIn("smtpd_sasl_auth_enable = no", self.main)

    def test_submission_requires_tls_and_dovecot_authentication(self):
        self.assertIn("submission inet", self.master)
        self.assertIn("smtpd_tls_security_level=encrypt", self.master)
        self.assertIn("smtpd_sasl_auth_enable=yes", self.master)
        self.assertIn("smtpd_sasl_type=dovecot", self.master)
        self.assertIn("smtpd_sasl_path=private/dovecot-auth/auth", self.master)

    def test_unauthenticated_relay_is_rejected(self):
        self.assertIn("reject_unauth_destination", self.main)
        self.assertIn("smtpd_relay_restrictions=permit_sasl_authenticated,reject", self.master)
        self.assertIn("mynetworks = 127.0.0.0/8 [::1]/128", self.main)

    def test_virtual_delivery_uses_mailbox_and_alias_maps(self):
        for mapping in ("virtual_domains", "virtual_mailboxes", "virtual_aliases"):
            self.assertTrue((POSTFIX / "maps" / mapping).is_file())
        self.assertIn("virtual_transport = lmtp:inet:dovecot:24", self.main)
        self.assertIn("texthash:/etc/postfix/maps/virtual_domains", self.main)
        self.assertIn("/etc/postfix/maps/$map", self.entrypoint)

    def test_postfix_scans_all_mail_paths_through_rspamd(self):
        self.assertIn("smtpd_milters = inet:rspamd:11332", self.main)
        self.assertIn("non_smtpd_milters = inet:rspamd:11332", self.main)
        self.assertIn("milter_default_action = tempfail", self.main)
        self.assertIn("milter_protocol = 6", self.main)
        self.assertIn("condition: service_healthy", COMPOSE.split("  rspamd:", 1)[1].split("  postfix:", 1)[0])

    def test_authenticated_submission_has_connection_message_and_recipient_limits(self):
        self.assertIn("anvil_rate_time_unit=60s", self.master)
        self.assertIn("smtpd_client_connection_rate_limit=20", self.master)
        self.assertIn("smtpd_client_connection_count_limit=10", self.master)
        self.assertIn("smtpd_client_message_rate_limit=60", self.master)
        self.assertIn("smtpd_client_recipient_rate_limit=100", self.master)

    def test_mail_operations_worker_is_opt_in_and_has_no_public_ports(self):
        block = COMPOSE.split("  mail-operations-worker:", 1)[1].split("  notification-worker:", 1)[0]
        self.assertIn('profiles: ["mail"]', block)
        self.assertIn('command: ["python", "-m", "app.mail_operations"]', block)
        self.assertIn("PICHO_MAIL_ALERT_PENDING_THRESHOLD", block)
        self.assertIn("PICHO_SUPPORT_EMAIL", block)
        self.assertNotIn("ports:", block)
        self.assertNotIn("/var/run/docker.sock", block)

    def test_tls_is_required_before_postfix_starts(self):
        self.assertIn("fullchain.pem", self.entrypoint)
        self.assertIn("privkey.pem", self.entrypoint)
        self.assertIn('postfix -c "$config_dir" check', self.entrypoint)
        self.assertIn('postfix -c "$config_dir" start-fg', self.entrypoint)

    def test_compose_isolated_opt_in_and_does_not_publish_host_ports(self):
        section = COMPOSE.split("  postfix:", 1)[1].split("  mail-adapter:", 1)[0]
        self.assertIn('profiles: ["mail"]', section)
        self.assertIn("- picho_mail", section)
        self.assertIn('      - "25"', section)
        self.assertIn('      - "587"', section)
        self.assertIn("ports:", section)
        self.assertIn('"${PICHO_MAIL_PUBLIC_BIND:-127.0.0.1}:25:25"', section)
        self.assertIn('"${PICHO_MAIL_PUBLIC_BIND:-127.0.0.1}:587:587"', section)
        self.assertIn("PICHO_MAIL_PUBLIC_BIND:-127.0.0.1", section)
        self.assertIn("/run/picho-mail/config", section)
        self.assertIn("/run/picho-mail/sasl", section)
        self.assertIn("picho_mail_maps:/etc/postfix/maps:ro", section)
        self.assertIn("picho_mail_data:/var/lib/postfix", section)
        self.assertNotIn("/var/run/docker.sock", section)

    def test_cloudflare_relay_uses_writable_ephemeral_config_not_read_only_etc(self):
        self.assertIn('postconf -c "$config_dir" -e "relayhost = [$relay_host]:$relay_port"', self.entrypoint)
        self.assertIn('smtp_sasl_password_maps = hash:$sasl_dir/sasl_passwd', self.entrypoint)
        self.assertIn('> "$sasl_dir/sasl_passwd"', self.entrypoint)
        self.assertNotIn("> /etc/postfix/sasl_passwd", self.entrypoint)


if __name__ == "__main__":
    unittest.main()
