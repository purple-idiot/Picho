import os
import unittest
from contextlib import contextmanager
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.auth import issue_access_token
from app.main import app
from app.mail_dns import (
    SELECTOR_PATTERN,
    _dmarc_is_valid,
    _dkim_encryption_key,
    _spf_is_valid,
    _validate_spf_policy,
    dkim_txt_matches,
)

SECRET = "test-only-secret-with-at-least-32-bytes"


class MailDnsBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "PICHO_AUTH_SECRET": SECRET,
            "PICHO_BOOTSTRAP_EMAIL": "operator@example.test",
            "PICHO_BOOTSTRAP_PASSWORD": "test-only-password",
            "PICHO_MAIL_HOSTNAME": "mx.picho.example",
            "PICHO_MAIL_SPF_RECORD": "v=spf1 mx -all",
        })
        self.env.start()
        self.session_validation = patch("app.auth.validate_session")
        self.session_validation.start()
        self.client = TestClient(app)
        self.tenant_id = str(uuid4())
        self.headers = {"Authorization": "Bearer " + issue_access_token(
            "mail-owner@example.test", "customer", SECRET, tenant_id=self.tenant_id)}

    def tearDown(self):
        self.client.close()
        self.session_validation.stop()
        self.env.stop()

    def test_dkim_dns_must_publish_the_generated_public_key(self):
        expected = "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8A"
        self.assertTrue(dkim_txt_matches('v=DKIM1; k=rsa; p=' + expected, expected))
        self.assertTrue(dkim_txt_matches('"v=DKIM1; p=' + expected + '"', expected))
        self.assertFalse(dkim_txt_matches('v=DKIM1; p=DIFFERENT', expected))
        self.assertFalse(dkim_txt_matches('v=DKIM1; p=', expected))

    def test_spf_requires_one_complete_policy(self):
        self.assertTrue(_spf_is_valid(["v=spf1 mx include:sender.example -all"]))
        self.assertFalse(_spf_is_valid(["v=spf1 mx", "v=spf1 -all"]))
        self.assertFalse(_spf_is_valid(["v=spf1 mx"]))
        self.assertFalse(_spf_is_valid(["not-spf"]))

    def test_customer_spf_policy_requires_one_complete_policy(self):
        self.assertEqual(_validate_spf_policy("v=spf1 mx include:sender.example -all"), "v=spf1 mx include:sender.example -all")
        with self.assertRaises(Exception):
            _validate_spf_policy("v=spf1 mx")
        with self.assertRaises(Exception):
            _validate_spf_policy("v=spf1 " + " ".join("include:s" + str(i) + ".example" for i in range(11)) + " -all")

    def test_spf_lookup_limit_counts_mechanisms_not_prefixes(self):
        # "all" and "ip4" do not consume DNS lookups; exp= is not counted.
        self.assertEqual(
            _validate_spf_policy("v=spf1 ip4:192.0.2.0/24 a mx -all"),
            "v=spf1 ip4:192.0.2.0/24 a mx -all",
        )
        self.assertEqual(
            _validate_spf_policy("v=spf1 mx exp=explain.example -all"),
            "v=spf1 mx exp=explain.example -all",
        )
        # Qualifiers do not change the mechanism being counted.
        self.assertEqual(
            _validate_spf_policy("v=spf1 +a -mx ~include:sender.example ?exists:%{i}.example -all"),
            "v=spf1 +a -mx ~include:sender.example ?exists:%{i}.example -all",
        )
        with self.assertRaises(Exception):
            _validate_spf_policy(
                "v=spf1 " + " ".join("include:s" + str(i) + ".example" for i in range(11)) + " -all"
            )

    def test_dmarc_requires_one_valid_policy(self):
        self.assertTrue(_dmarc_is_valid(["v=DMARC1; p=none; adkim=r"]))
        self.assertTrue(_dmarc_is_valid(["v=DMARC1; p=reject"]))
        self.assertFalse(_dmarc_is_valid(["v=DMARC1; p=invalid"]))
        self.assertFalse(_dmarc_is_valid(["v=DMARC1; p=none", "v=DMARC1; p=reject"]))

    def test_dkim_encryption_key_accepts_unpadded_urlsafe_base64(self):
        import base64
        raw = bytes(range(32))
        encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
        with patch.dict(os.environ, {"PICHO_MAIL_DKIM_ENCRYPTION_KEY": encoded}):
            self.assertEqual(_dkim_encryption_key(), raw)

    def test_dkim_selector_rejects_dot_and_edge_hyphens(self):
        self.assertTrue(SELECTOR_PATTERN.fullmatch("picho-2026"))
        self.assertFalse(SELECTOR_PATTERN.fullmatch("-picho"))
        self.assertFalse(SELECTOR_PATTERN.fullmatch("picho.2026"))

    def test_mail_dns_challenge_requires_authentication(self):
        response = self.client.post("/api/v1/customer/mail/domains/" + str(uuid4()) + "/dns/challenge")
        self.assertEqual(response.status_code, 401)

    def test_dkim_generation_fails_closed_without_encryption_key(self):
        with patch.dict(os.environ, {"PICHO_MAIL_DKIM_ENCRYPTION_KEY": ""}):
            response = self.client.post(
                "/api/v1/customer/mail/domains/" + str(uuid4()) + "/dkim",
                headers=self.headers,
            )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"], "mail_dkim_encryption_key_not_configured")

    def test_dns_status_requires_customer_role(self):
        operator = {"Authorization": "Bearer " + issue_access_token(
            "operator@example.test", "operator", SECRET)}
        response = self.client.get(
            "/api/v1/customer/mail/domains/" + str(uuid4()) + "/dns/status",
            headers=operator,
        )
        self.assertEqual(response.status_code, 403)

    def test_dns_record_plan_is_tenant_scoped_and_never_contains_private_key(self):
        domain_id = uuid4()
        row = {
            "domain_name": "customer.example",
            "status": "verified",
            "verification_token": "challenge-token",
            "dkim_selector": "picho",
            "dkim_public_key": "PUBLICKEY",
            "dkim_status": "configured",
            "spf_record": "v=spf1 mx include:sender.example -all",
        }

        class Cursor:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def execute(self, query, params):
                self.params = params
            def fetchone(self):
                return row

        class Connection:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def cursor(self):
                return Cursor()

        with patch("app.mail_dns.connect", return_value=Connection()):
            response = self.client.get(
                f"/api/v1/customer/mail/domains/{domain_id}/dns/records",
                headers=self.headers,
            )
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(result["domain"], "customer.example")
        by_type = {(r["type"], r["name"]): r for r in result["records"]}
        self.assertEqual(by_type[("MX", "customer.example")]["value"], "mx.picho.example.")
        self.assertEqual(by_type[("TXT", "customer.example")]["value"], "v=spf1 mx include:sender.example -all")
        self.assertIn(("TXT", "picho._domainkey.customer.example"), by_type)
        self.assertNotIn("private_key", response.text)

    def test_dns_record_plan_does_not_leak_other_tenant_domain(self):
        domain_id = uuid4()

        class Cursor:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def execute(self, query, params):
                self.params = params
            def fetchone(self):
                return None

        class Connection:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def cursor(self):
                return Cursor()

        with patch("app.mail_dns.connect", return_value=Connection()):
            response = self.client.get(
                f"/api/v1/customer/mail/domains/{domain_id}/dns/records",
                headers=self.headers,
            )
        self.assertEqual(response.status_code, 404)


    def test_verified_website_domain_does_not_get_a_second_mail_txt_challenge(self):
        domain_id = uuid4()
        row = {"domain_name": "apsire.co.in", "status": "verified"}

        class Cursor:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def execute(self, query, params): self.query = query
            def fetchone(self): return row

        class Connection:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def cursor(self): return Cursor()

        with patch("app.mail_dns.connect", return_value=Connection()):
            response = self.client.post(
                f"/api/v1/customer/mail/domains/{domain_id}/dns/challenge",
                headers=self.headers,
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["verified"])
        self.assertEqual(response.json()["domain_name"], "apsire.co.in")
        self.assertEqual(response.json()["ownership_source"], "existing_picho_domain_verification")
        self.assertNotIn("record_value", response.json())


    def test_txt_managed_mail_dns_does_not_require_a_cloudflare_zone(self):
        from types import SimpleNamespace
        from app.mail_dns import mail_dns_status

        domain = {
            "domain_name": "customer.example",
            "status": "verified",
            "dkim_selector": "picho",
            "dkim_public_key": "PUBLICKEY",
            "provider_zone_id": None,
            "provider_name": None,
            "connection_hostname": "customer.example",
            "connection_type": "txt",
            "connection_status": "active",
        }

        class Cursor:
            def __init__(self):
                self.read_domain = True
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def execute(self, query, params): pass
            def fetchone(self):
                if self.read_domain:
                    self.read_domain = False
                    return domain
                return None

        class Connection:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def cursor(self): return Cursor()

        def txt(name):
            records = {
                # Shared Brevo relay does not require a customer-apex SPF record.
                "customer.example": [],
                "_dmarc.customer.example": ["v=DMARC1; p=none"],
                "picho._domainkey.customer.example": ["v=DKIM1; k=rsa; p=PUBLICKEY"],
            }
            return records.get(name, [])

        with patch("app.mail_dns.connect", side_effect=[Connection(), Connection()]), \
             patch("app.mail_dns.dns.resolver.resolve", return_value=[
                 SimpleNamespace(exchange="mx.picho.example.")
             ]), \
             patch("app.mail_dns.txt_values", side_effect=txt), \
             patch.dict(os.environ, {"PICHO_MAIL_HOSTNAME": "mx.picho.example"}):
            result = mail_dns_status(uuid4(), {"tenant_id": self.tenant_id})

        self.assertTrue(result["verified"])
        self.assertNotIn("cloudflare", result["checks"])
        self.assertTrue(all(check["ok"] for check in result["checks"].values()))

if __name__ == "__main__":
    unittest.main()
