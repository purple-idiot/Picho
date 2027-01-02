import hashlib
import hmac
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient

import app.mail_adapter as adapter


class MailAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.maps = root / "maps"
        self.state = root / "state" / "adapter.sqlite3"
        self.dkim = root / "dkim"
        self.stack = patch.multiple(adapter, MAP_ROOT=self.maps, STATE_DB=self.state, DKIM_ROOT=self.dkim)
        self.stack.start()
        self.env = patch.dict(os.environ, {"PICHO_MAIL_PROVISIONER_TOKEN": "test-token-with-at-least-32-bytes"})
        self.env.start()
        self.client = TestClient(adapter.app)
        self.token = b"test-token-with-at-least-32-bytes"

    def tearDown(self):
        self.client.close()
        self.env.stop()
        self.stack.stop()
        self.temp.cleanup()

    def request(self, method, path, payload, key="picho-mail:test:0001"):
        body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
        timestamp = str(int(time.time()))
        signature = hmac.new(self.token, timestamp.encode() + b"\n" + method.encode() + b"\n" + path.encode() + b"\n" + body, hashlib.sha256).hexdigest()
        return self.client.request(method, path, content=body, headers={
            "Authorization": "Bearer " + self.token.decode(),
            "Content-Type": "application/json",
            "Idempotency-Key": key,
            "X-Picho-Timestamp": timestamp,
            "X-Picho-Signature": signature,
        })

    def test_create_mailbox_atomically_populates_domain_and_mailbox_maps(self):
        result = self.request("POST", "/v1/mailboxes", {
            "email": "info@example.test", "password_hash": "$6$rounds=210000$salt$" + "a" * 86,
            "quota_bytes": 10485760,
        })
        self.assertEqual(result.status_code, 200, result.text)
        self.assertIn("example.test OK", (self.maps / "virtual_domains").read_text())
        self.assertIn("info@example.test example.test/info/Maildir/", (self.maps / "virtual_mailboxes").read_text())

    def test_idempotent_replay_and_conflicting_replay(self):
        payload = {"email": "sales@example.test", "password_hash": "$6$rounds=210000$salt$" + "a" * 86,
                   "quota_bytes": 10485760}
        first = self.request("POST", "/v1/mailboxes", payload, "picho-mail:test:replay")
        second = self.request("POST", "/v1/mailboxes", payload, "picho-mail:test:replay")
        conflict = self.request("POST", "/v1/mailboxes", {**payload, "quota_bytes": 20971520},
                                "picho-mail:test:replay")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(conflict.status_code, 409)

    def test_authentication_rejects_bad_signature(self):
        result = self.client.post("/v1/mailboxes", content=b"{}", headers={
            "Authorization": "Bearer " + self.token.decode(),
            "Content-Type": "application/json", "Idempotency-Key": "picho-mail:test:bad",
            "X-Picho-Timestamp": str(int(time.time())), "X-Picho-Signature": "0" * 64,
        })
        self.assertEqual(result.status_code, 401)

    def test_suspend_and_reactivate_update_mailbox_map(self):
        create = self.request("POST", "/v1/mailboxes", {
            "email": "info@example.test", "password_hash": "$6$rounds=210000$salt$" + "a" * 86,
            "quota_bytes": 10485760,
        }, "picho-mail:test:create")
        self.assertEqual(create.status_code, 200)
        mailbox_id = "00000000-0000-0000-0000-000000000001"
        suspend = self.request("POST", f"/v1/mailboxes/{mailbox_id}/suspend",
                               {"email": "info@example.test"}, "picho-mail:test:suspend")
        self.assertEqual(suspend.status_code, 200, suspend.text)
        self.assertNotIn("info@example.test", (self.maps / "virtual_mailboxes").read_text())
        reactivate = self.request("POST", f"/v1/mailboxes/{mailbox_id}/reactivate",
                                  {"email": "info@example.test", "quota_bytes": 10485760},
                                  "picho-mail:test:reactivate")
        self.assertEqual(reactivate.status_code, 200, reactivate.text)
        self.assertIn("info@example.test", (self.maps / "virtual_mailboxes").read_text())

    def test_alias_is_added_to_virtual_alias_map(self):
        result = self.request("POST", "/v1/aliases", {
            "address": "sales@example.test", "destination": "info@example.test",
        })
        self.assertEqual(result.status_code, 200, result.text)
        self.assertIn("sales@example.test info@example.test", (self.maps / "virtual_aliases").read_text())

    def test_delete_alias_removes_only_the_requested_alias(self):
        alias_id = "00000000-0000-0000-0000-000000000003"
        for address, destination, key in (
            ("sales@example.test", "info@example.test", "picho-mail:test:alias-a"),
            ("support@example.test", "info@example.test", "picho-mail:test:alias-b"),
        ):
            created = self.request("POST", "/v1/aliases", {
                "address": address, "destination": destination,
            }, key)
            self.assertEqual(created.status_code, 200, created.text)
        deleted = self.request("DELETE", f"/v1/aliases/{alias_id}",
                                {"address": "sales@example.test"},
                                "picho-mail:test:alias-delete")
        self.assertEqual(deleted.status_code, 200, deleted.text)
        contents = (self.maps / "virtual_aliases").read_text()
        self.assertNotIn("sales@example.test", contents)
        self.assertIn("support@example.test info@example.test", contents)
        self.assertIn("example.test OK", (self.maps / "virtual_domains").read_text())
        second = self.request("DELETE", f"/v1/aliases/{alias_id}",
                              {"address": "support@example.test"},
                              "picho-mail:test:alias-delete-second")
        self.assertEqual(second.status_code, 200, second.text)
        self.assertNotIn("example.test", (self.maps / "virtual_domains").read_text())

    def test_delete_mailbox_removes_aliases_pointing_to_it(self):
        mailbox_id = "00000000-0000-0000-0000-000000000002"
        alias = self.request("POST", "/v1/aliases", {
            "address": "sales@example.test", "destination": "info@example.test",
        }, "picho-mail:test:alias-delete")
        self.assertEqual(alias.status_code, 200)
        deleted = self.request("DELETE", f"/v1/mailboxes/{mailbox_id}",
                               {"email": "info@example.test"}, "picho-mail:test:delete")
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertNotIn("sales@example.test", (self.maps / "virtual_aliases").read_text())
        self.assertNotIn("example.test", (self.maps / "virtual_domains").read_text())

    def test_domain_delete_removes_only_that_domains_dkim_key_and_maps(self):
        domain_id = "00000000-0000-0000-0000-000000000004"
        for index, domain in enumerate(("alpha.example.test", "beta.example.test"), start=1):
            result = self.request(
                "POST",
                f"/v1/domains/00000000-0000-0000-0000-{index:012d}/dkim",
                {"domain_name": domain, "selector": "picho",
                 "private_key_pem": "-----BEGIN PRIVATE KEY-----\\nkey-data\\n-----END PRIVATE KEY-----"},
                f"picho-mail:test:dkim-clean-{index}",
            )
            self.assertEqual(result.status_code, 200, result.text)
        deleted = self.request(
            "DELETE", f"/v1/domains/{domain_id}",
            {"domain_name": "alpha.example.test", "selector": "picho"},
            "picho-mail:test:dkim-domain-delete",
        )
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertFalse((self.dkim / "alpha.example.test.picho.key").exists())
        self.assertTrue((self.dkim / "beta.example.test.picho.key").exists())
        self.assertNotIn("alpha.example.test", (self.dkim / "selector.map").read_text())
        self.assertIn("beta.example.test picho", (self.dkim / "selector.map").read_text())

    def test_dkim_maps_preserve_multiple_customer_domains(self):
        for index, domain in enumerate(("alpha.example.test", "beta.example.test"), start=1):
            result = self.request(
                "POST",
                f"/v1/domains/00000000-0000-0000-0000-{index:012d}/dkim",
                {
                    "domain_name": domain,
                    "selector": "picho",
                    "private_key_pem": "-----BEGIN PRIVATE KEY-----\\nkey-data\\n-----END PRIVATE KEY-----",
                },
                f"picho-mail:test:dkim-{index}",
            )
            self.assertEqual(result.status_code, 200, result.text)
        selector_map = (self.dkim / "selector.map").read_text()
        path_map = (self.dkim / "path.map").read_text()
        self.assertIn("alpha.example.test picho", selector_map)
        self.assertIn("beta.example.test picho", selector_map)
        self.assertIn("/var/lib/rspamd/dkim/alpha.example.test.picho.key", path_map)
        self.assertIn("/var/lib/rspamd/dkim/beta.example.test.picho.key", path_map)

    def test_adapter_compose_service_is_private_and_postfix_maps_are_read_only(self):
        compose = (Path(__file__).resolve().parents[2] / "deploy" / "compose.yaml").read_text()
        adapter_block = compose.split("\n  mail-adapter:\n", 1)[1].split("\n  dovecot:\n", 1)[0]
        postfix_block = compose.split("\n  postfix:\n", 1)[1].split("\n  mail-adapter:\n", 1)[0]
        self.assertIn('profiles: ["mail"]', adapter_block)
        self.assertIn("picho_mail_maps:/var/lib/picho-mail/maps", adapter_block)
        self.assertIn("- picho_mail_control", adapter_block)
        self.assertNotIn("depends_on:", adapter_block)
        self.assertNotIn("TLS", adapter_block)
        self.assertNotIn("\n    ports:", adapter_block)
        self.assertIn("picho_mail_control:\n    driver: bridge\n    internal: true", compose)
        self.assertIn("picho_mail_maps:/etc/postfix/maps:ro", postfix_block)

    def test_dkim_key_is_written_with_private_permissions(self):
        result = self.request("POST", "/v1/domains/00000000-0000-0000-0000-000000000001/dkim", {
            "domain_name": "example.test", "selector": "picho",
            "private_key_pem": "-----BEGIN PRIVATE KEY-----\nkey-data\n-----END PRIVATE KEY-----",
        })
        self.assertEqual(result.status_code, 200, result.text)
        path = self.dkim / "example.test.picho.key"
        self.assertTrue(path.is_file())
        self.assertEqual(path.stat().st_mode & 0o777, 0o640)
        selector_map = (self.dkim / "selector.map").read_text()
        path_map = (self.dkim / "path.map").read_text()
        self.assertEqual(selector_map, "example.test picho\n")
        self.assertEqual(path_map, "example.test /var/lib/rspamd/dkim/example.test.picho.key\n")


if __name__ == "__main__":
    unittest.main()
