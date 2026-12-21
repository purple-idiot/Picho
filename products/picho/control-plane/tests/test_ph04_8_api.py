"""PH-04.8 site-level deployment status API contract tests."""
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from app.main import app, current_user

CUSTOMER_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
SITE_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
USER = {
    "id": "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
    "email": "developer@example.com",
    "display_name": "Developer",
    "is_platform_admin": False,
}


class PH048DeploymentStatusTests(unittest.TestCase):
    def setUp(self):
        app.dependency_overrides[current_user] = lambda: USER
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.clear()

    @patch("app.main.get_site_deployment_status")
    @patch("app.main.customer_membership", return_value=("viewer", "Example Ltd"))
    def test_customer_member_can_read_site_deployment_status(self, _membership, get_status):
        get_status.return_value = {
            "site": {"id": SITE_ID, "name": "Marketing", "slug": "marketing", "status": "active"},
            "current_deployment": {"id": "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee", "status": "active"},
            "last_successful_deployment": None,
            "history": [], "history_limit": 20, "returned_count": 0,
            "failed_count": 0, "rollback_count": 0,
        }
        response = self.client.get(
            f"/api/v1/customers/{CUSTOMER_ID}/sites/{SITE_ID}/deployment-status"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["current_deployment"]["status"], "active")
        get_status.assert_called_once()
        self.assertEqual(get_status.call_args.args[0].hex, CUSTOMER_ID.replace("-", ""))
        self.assertEqual(get_status.call_args.args[1].hex, SITE_ID.replace("-", ""))
        self.assertEqual(get_status.call_args.args[2], 20)

    @patch("app.main.get_site_deployment_status")
    @patch("app.main.customer_membership", return_value=("owner", "Example Ltd"))
    def test_history_limit_is_forwarded(self, _membership, get_status):
        get_status.return_value = {
            "site": {}, "current_deployment": None, "last_successful_deployment": None,
            "history": [], "history_limit": 5, "returned_count": 0,
            "failed_count": 0, "rollback_count": 0,
        }
        response = self.client.get(
            f"/api/v1/customers/{CUSTOMER_ID}/sites/{SITE_ID}/deployment-status?limit=5"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(get_status.call_args.args[2], 5)

    def test_history_limit_is_bounded(self):
        response = self.client.get(
            f"/api/v1/customers/{CUSTOMER_ID}/sites/{SITE_ID}/deployment-status?limit=101"
        )
        self.assertEqual(response.status_code, 422)

    @patch("app.main.get_site_deployment_status")
    @patch("app.main.customer_membership", return_value=("viewer", "Example Ltd"))
    def test_non_member_is_denied(self, _membership, get_status):
        _membership.side_effect = __import__("fastapi").HTTPException(
            status_code=403, detail="customer_membership_required"
        )
        response = self.client.get(
            f"/api/v1/customers/{CUSTOMER_ID}/sites/{SITE_ID}/deployment-status"
        )
        self.assertEqual(response.status_code, 403)
        get_status.assert_not_called()


if __name__ == "__main__":
    unittest.main()
