"""Smoke tests for the bundled Picho customer/admin console."""
import unittest

from fastapi.testclient import TestClient

from app.main import app


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_root_serves_console_shell(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Picho Console", response.text)
        self.assertIn("./app.js", response.text)

    def test_mail_console_loads_persisted_brevo_status_for_both_roles(self):
        response = self.client.get("/picho-mail.js")
        self.assertEqual(response.status_code, 200)
        self.assertIn("/api/v1/customer/mail/brevo-status", response.text)
        self.assertIn("/api/v1/admin/mail/brevo-status", response.text)
        self.assertIn("Brevo: not registered", response.text)
        self.assertIn("dns_publication_status", response.text)
        self.assertIn("TXT-managed · no Brevo integration", response.text)

    def test_operator_domain_console_loads_dns_audit_history(self):
        response = self.client.get("/picho-domain-console.js")
        self.assertEqual(response.status_code, 200)
        self.assertIn("/api/v1/admin/domain-connections/", response.text)
        self.assertIn("/dns-audit?limit=50", response.text)
        self.assertIn("DNS change audit", response.text)
        self.assertIn("error_code", response.text)

    def test_static_assets_are_served(self):
        for asset in ("styles.css", "app.js", "picho-api.js", "picho-mail.js", "picho-domain-console.js"):
            with self.subTest(asset=asset):
                response = self.client.get(f"/{asset}")
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.text)


if __name__ == "__main__":
    unittest.main()
