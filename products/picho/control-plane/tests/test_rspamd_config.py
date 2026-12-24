"""Static wiring and policy tests for the isolated Rspamd service."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
COMPOSE = (DEPLOY / "compose.yaml").read_text(encoding="utf-8")
POSTFIX = (DEPLOY / "postfix" / "main.cf").read_text(encoding="utf-8")
RSPAMD = DEPLOY / "rspamd" / "local.d"


class RspamdConfigurationTests(unittest.TestCase):
    def test_rspamd_is_opt_in_private_and_reads_dkim_volume_read_only(self):
        block = COMPOSE.split("\n  rspamd:\n", 1)[1].split("\n  postfix:\n", 1)[0]
        self.assertIn('profiles: ["mail"]', block)
        self.assertIn("rspamd/rspamd:3.11", block)
        self.assertIn('      - "11332"', block)
        self.assertNotIn("\n    ports:", block)
        self.assertIn("picho_mail_dkim:/var/lib/rspamd/dkim:ro", block)
        self.assertIn('      - "10001"', block)
        self.assertIn("condition: service_healthy", block)
        self.assertIn("rspamc -h 127.0.0.1:11334 stat", block)
        self.assertNotIn("/var/run/docker.sock", block)

    def test_postfix_fails_closed_when_rspamd_milter_is_unavailable(self):
        self.assertIn("smtpd_milters = inet:rspamd:11332", POSTFIX)
        self.assertIn("non_smtpd_milters = inet:rspamd:11332", POSTFIX)
        self.assertIn("milter_default_action = tempfail", POSTFIX)

    def test_rspamd_signs_only_authenticated_outbound_mail(self):
        config = (RSPAMD / "dkim_signing.conf").read_text(encoding="utf-8")
        self.assertIn("sign_authenticated = true", config)
        self.assertIn("sign_local = false", config)
        self.assertIn("sign_inbound = false", config)
        self.assertIn('use_domain = "header"', config)
        self.assertIn("use_esld = false", config)
        self.assertIn("selector_map =", config)
        self.assertIn("path_map =", config)
        self.assertIn("try_fallback = false", config)

    def test_rspamd_milter_listens_on_private_container_interface(self):
        config = (RSPAMD / "worker-proxy.inc").read_text(encoding="utf-8")
        self.assertIn('bind_socket = "0.0.0.0:11332"', config)
        self.assertIn("milter = yes", config)
        self.assertIn('upstream "local"', config)

    def test_spam_actions_are_explicit(self):
        config = (RSPAMD / "actions.conf").read_text(encoding="utf-8")
        self.assertIn("add_header = 6", config)
        self.assertIn("reject = 15", config)

    def test_adapter_seeds_maps_before_rspamd_starts(self):
        entrypoint = (ROOT / "control-plane" / "mail-adapter-entrypoint.sh").read_text(encoding="utf-8")
        self.assertIn("selector.map path.map", entrypoint)
        self.assertIn("install -o 10001 -g 10001 -m 0644", entrypoint)
        block = COMPOSE.split("\n  rspamd:\n", 1)[1].split("\n  postfix:\n", 1)[0]
        self.assertIn("mail-adapter:", block)
        self.assertIn("condition: service_healthy", block)


if __name__ == "__main__":
    unittest.main()
