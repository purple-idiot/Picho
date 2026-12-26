import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.main import app


class PichoHealthTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()

    def test_liveness_does_not_depend_on_database(self):
        response = self.client.get("/health/live")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")

    @patch("app.main.database_is_ready", return_value=True)
    def test_readiness_succeeds_when_database_is_ready(self, database_check):
        response = self.client.get("/health/ready")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ready")
        database_check.assert_called_once_with()

    @patch("app.main.database_is_ready", return_value=False)
    def test_readiness_fails_closed_when_database_is_unavailable(self, database_check):
        response = self.client.get("/health/ready")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"], "database_unavailable")
        database_check.assert_called_once_with()

    def test_platform_reports_provisioning_is_disabled(self):
        response = self.client.get("/api/v1/platform")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["product"], "Picho Hosting")
        self.assertEqual(payload["hosting_modes"], ["shared", "dedicated"])
        self.assertFalse(payload["customer_provisioning_enabled"])
        self.assertEqual(payload["mail_hosting"], "implemented_not_production_qualified")
        self.assertFalse(payload["mail_service_enabled"])
        self.assertEqual(payload["mail_components"]["postfix"], "implemented_unqualified")
        self.assertEqual(payload["mail_components"]["dovecot"], "implemented_unqualified")
        self.assertEqual(payload["mail_components"]["rspamd"], "implemented_unqualified")
        self.assertFalse(payload["billing_enabled"])
        self.assertEqual(payload["cloudflare_integration"], "operator_dns_api_additive_only")


if __name__ == "__main__":
    unittest.main()
