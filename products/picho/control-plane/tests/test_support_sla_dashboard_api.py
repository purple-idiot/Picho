import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.auth import issue_access_token
from app.main import app


class SupportSlaDashboardApiTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "PICHO_AUTH_SECRET": "test-only-secret-with-at-least-32-bytes",
        })
        self.env.start()
        self.session_validation = patch("app.auth.validate_session")
        self.session_validation.start()
        self.client = TestClient(app)
        self.operator = issue_access_token(
            "operator@example.test", "operator",
            "test-only-secret-with-at-least-32-bytes")
        self.customer = issue_access_token(
            "customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=str(uuid4()))

    def tearDown(self):
        self.client.close()
        self.session_validation.stop()
        self.env.stop()

    def test_sla_summary_is_operator_only(self):
        expected = {
            "active": 5, "breached": 2, "approaching": 1, "on_track": 2,
            "completed": 3, "response_samples": 8, "response_compliant": 7,
            "response_compliance_percent": 87.5, "resolution_samples": 6,
            "resolution_compliant": 5, "resolution_compliance_percent": 83.3,
            "breach_events_24h": 2, "approaching_window_minutes": 60,
        }
        with patch("app.main.sla_dashboard_summary", return_value=expected) as summary:
            denied = self.client.get(
                "/api/v1/admin/support/sla/summary",
                headers={"Authorization": "Bearer " + self.customer})
            allowed = self.client.get(
                "/api/v1/admin/support/sla/summary?approaching_minutes=90",
                headers={"Authorization": "Bearer " + self.operator})
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(allowed.json(), expected)
        summary.assert_called_once_with(approaching_minutes=90)

    def test_sla_ticket_list_validates_bucket_and_pagination(self):
        rows = [{
            "ticket_id": str(uuid4()), "subject": "Website issue",
            "response_health": "approaching", "resolution_health": "on_track",
        }]
        with patch("app.main.list_sla_tickets", return_value=rows) as listing:
            response = self.client.get(
                "/api/v1/admin/support/sla/tickets?bucket=approaching&limit=20&offset=40&approaching_minutes=45",
                headers={"Authorization": "Bearer " + self.operator})
            invalid = self.client.get(
                "/api/v1/admin/support/sla/tickets?bucket=private",
                headers={"Authorization": "Bearer " + self.operator})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), rows)
        listing.assert_called_once_with(
            bucket="approaching", limit=20, offset=40, approaching_minutes=45)
        self.assertEqual(invalid.status_code, 422)

    def test_sla_audit_is_operator_only_and_returns_404_without_sla(self):
        ticket_id = uuid4()
        events = [{"event_type": "response_breached", "actor_role": "system"}]
        with patch("app.main.sla_ticket_audit", return_value=events) as audit:
            denied = self.client.get(
                f"/api/v1/admin/support/sla/tickets/{ticket_id}/audit",
                headers={"Authorization": "Bearer " + self.customer})
            allowed = self.client.get(
                f"/api/v1/admin/support/sla/tickets/{ticket_id}/audit?limit=25",
                headers={"Authorization": "Bearer " + self.operator})
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(allowed.json(), events)
        audit.assert_called_once_with(ticket_id, limit=25)

        with patch("app.main.sla_ticket_audit", return_value=None):
            missing = self.client.get(
                f"/api/v1/admin/support/sla/tickets/{ticket_id}/audit",
                headers={"Authorization": "Bearer " + self.operator})
        self.assertEqual(missing.status_code, 404)


if __name__ == "__main__":
    unittest.main()
