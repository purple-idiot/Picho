"""PH-04.9 deployment cancellation and retry API contract tests."""
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from app.main import app, current_user

CUSTOMER_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
DEPLOYMENT_ID = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
USER = {
    "id": "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
    "email": "developer@example.com",
    "display_name": "Developer",
    "is_platform_admin": False,
}


class PH049DeploymentOperationsTests(unittest.TestCase):
    def setUp(self):
        app.dependency_overrides[current_user] = lambda: USER
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.clear()

    @patch("app.main.cancel_deployment_record", return_value={
        "id": DEPLOYMENT_ID, "site_id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
        "status": "cancelled",
    })
    @patch("app.main.require_writer", return_value=("developer", "Example Ltd"))
    def test_writer_can_cancel_waiting_deployment(self, _writer, cancel):
        response = self.client.post(
            f"/api/v1/customers/{CUSTOMER_ID}/deployments/{DEPLOYMENT_ID}/cancel"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "cancelled")
        cancel.assert_called_once()

    @patch("app.main.cancel_deployment_record")
    @patch("app.main.require_writer", side_effect=__import__("fastapi").HTTPException(
        status_code=403, detail="customer_developer_role_required"
    ))
    def test_viewer_cannot_cancel_deployment(self, _writer, cancel):
        response = self.client.post(
            f"/api/v1/customers/{CUSTOMER_ID}/deployments/{DEPLOYMENT_ID}/cancel"
        )
        self.assertEqual(response.status_code, 403)
        cancel.assert_not_called()

    @patch("app.main.retry_deployment_record", return_value={
        "id": "ffffffff-ffff-4fff-8fff-ffffffffffff",
        "site_id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
        "status": "validated", "publication_action": "publish",
        "rollback_target_id": None, "retry_of_deployment_id": DEPLOYMENT_ID,
        "idempotency_key": "retry-release-01", "execution_enabled": True,
    })
    @patch("app.main.require_writer", return_value=("developer", "Example Ltd"))
    def test_writer_can_retry_failed_deployment(self, _writer, retry):
        response = self.client.post(
            f"/api/v1/customers/{CUSTOMER_ID}/deployments/{DEPLOYMENT_ID}/retry",
            headers={"Idempotency-Key": "retry-release-01"},
        )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["retry_of_deployment_id"], DEPLOYMENT_ID)
        retry.assert_called_once()

    def test_platform_advertises_deployment_controls(self):
        response = self.client.get("/api/v1/platform")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["deployment_cancellation_enabled"])
        self.assertTrue(response.json()["deployment_retry_enabled"])

    @patch("app.main.psycopg.connect")
    def test_admin_overview_reports_static_deployment_execution_enabled(self, connect):
        admin = dict(USER, is_platform_admin=True)
        app.dependency_overrides[current_user] = lambda: admin
        connection = connect.return_value.__enter__.return_value
        connection.execute.return_value.fetchone.return_value = (0,)
        response = self.client.get("/api/v1/admin/overview")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["deployment_execution_enabled"], 1)

    def test_retry_requires_idempotency_key(self):
        response = self.client.post(
            f"/api/v1/customers/{CUSTOMER_ID}/deployments/{DEPLOYMENT_ID}/retry"
        )
        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
