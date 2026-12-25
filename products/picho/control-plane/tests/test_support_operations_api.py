import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.auth import issue_access_token
from app.main import app


class SupportOperationsApiTests(unittest.TestCase):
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

    def test_summary_is_operator_only(self):
        with patch("app.main.notification_summary", return_value={
            "pending": 2, "processing": 1, "sent": 8, "dead": 3
        }) as summary:
            denied = self.client.get("/api/v1/admin/support/notifications/summary",
                headers={"Authorization": "Bearer " + self.customer})
            allowed = self.client.get("/api/v1/admin/support/notifications/summary",
                headers={"Authorization": "Bearer " + self.operator})
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(allowed.json()["dead"], 3)
        summary.assert_called_once_with()

    def test_notification_list_validates_pagination_and_exposes_no_payload(self):
        rows = [{
            "id": str(uuid4()), "ticket_id": str(uuid4()), "status": "dead",
            "event_type": "customer_replied", "attempts": 8,
            "last_error": "smtp unavailable",
        }]
        with patch("app.main.list_notifications", return_value=rows) as listing:
            response = self.client.get(
                "/api/v1/admin/support/notifications?status=dead&limit=25&offset=50",
                headers={"Authorization": "Bearer " + self.operator})
            invalid = self.client.get(
                "/api/v1/admin/support/notifications?status=unknown",
                headers={"Authorization": "Bearer " + self.operator})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("payload", response.json()[0])
        listing.assert_called_once_with(status="dead", limit=25, offset=50)
        self.assertEqual(invalid.status_code, 422)

    def test_retry_only_requeues_dead_event(self):
        event_id = uuid4()
        with patch("app.main.retry_dead_notification", return_value={
            "id": str(event_id), "status": "pending", "attempts": 0
        }) as retry:
            response = self.client.post(
                f"/api/v1/admin/support/notifications/{event_id}/retry",
                headers={"Authorization": "Bearer " + self.operator})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "pending")
        retry.assert_called_once_with(event_id)

    def test_retry_conflict_when_event_is_not_dead(self):
        event_id = uuid4()
        with patch("app.main.retry_dead_notification", return_value=None):
            response = self.client.post(
                f"/api/v1/admin/support/notifications/{event_id}/retry",
                headers={"Authorization": "Bearer " + self.operator})
        self.assertEqual(response.status_code, 409)


if __name__ == "__main__":
    unittest.main()
