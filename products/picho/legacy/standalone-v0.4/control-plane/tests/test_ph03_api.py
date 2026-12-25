"""PH-03 HTTP contract tests for tenant-scoped site and deployment APIs."""
import unittest
from unittest.mock import AsyncMock
from unittest.mock import patch
from uuid import UUID

from fastapi.testclient import TestClient

from app.main import app, current_user


CUSTOMER_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
SITE_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
SERVICE_ID = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
USER = {
    "id": "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
    "email": "developer@example.com",
    "display_name": "Developer",
    "is_platform_admin": False,
}


class PH03APITests(unittest.TestCase):
    def setUp(self):
        app.dependency_overrides[current_user] = lambda: USER
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.clear()

    @patch("app.main.create_site_record")
    @patch("app.main.customer_membership", return_value=("viewer", "Example Ltd"))
    def test_viewer_cannot_create_site(self, _membership, create_site):
        response = self.client.post(
            f"/api/v1/customers/{CUSTOMER_ID}/sites",
            json={"hosting_service_id": SERVICE_ID, "name": "Marketing Site", "slug": "marketing"},
        )
        self.assertEqual(response.status_code, 403)
        create_site.assert_not_called()

    @patch("app.main.list_site_records", return_value=[])
    @patch("app.main.customer_membership", return_value=("viewer", "Example Ltd"))
    def test_viewer_can_list_customer_sites(self, _membership, list_sites):
        response = self.client.get(f"/api/v1/customers/{CUSTOMER_ID}/sites")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])
        list_sites.assert_called_once_with(UUID(CUSTOMER_ID))

    @patch("app.main.create_site_record")
    @patch("app.main.customer_membership", return_value=("developer", "Example Ltd"))
    def test_developer_can_create_site(self, _membership, create_site):
        create_site.return_value = {
            "id": SITE_ID, "customer_id": CUSTOMER_ID, "hosting_service_id": SERVICE_ID,
            "name": "Marketing Site", "slug": "marketing", "status": "active",
        }
        response = self.client.post(
            f"/api/v1/customers/{CUSTOMER_ID}/sites",
            json={"hosting_service_id": SERVICE_ID, "name": "Marketing Site", "slug": "marketing"},
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["slug"], "marketing")
        create_site.assert_called_once()

    @patch("app.main.persist_artifact", new_callable=AsyncMock)
    @patch("app.main.customer_membership", return_value=("developer", "Example Ltd"))
    def test_developer_can_upload_artifact(self, _membership, persist):
        persist.return_value = {"sha256": "a" * 64, "size_bytes": 42, "validation_status": "pending"}
        response = self.client.post(
            f"/api/v1/customers/{CUSTOMER_ID}/artifacts",
            files={"file": ("site.zip", b"fake-zip-bytes", "application/zip")},
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["sha256"], "a" * 64)
        self.assertEqual(response.json()["validation_status"], "pending")
        persist.assert_awaited_once()

    @patch("app.main.verify_domain_dns")
    @patch("app.main.customer_membership", return_value=("viewer", "Example Ltd"))
    def test_viewer_cannot_verify_domain(self, _membership, verify_domain):
        response = self.client.post(
            f"/api/v1/customers/{CUSTOMER_ID}/domains/{SITE_ID}/verify"
        )
        self.assertEqual(response.status_code, 403)
        verify_domain.assert_not_called()

    @patch("app.main.create_deployment_record")
    @patch("app.main.customer_membership", return_value=("developer", "Example Ltd"))
    def test_deployment_request_is_accepted_for_static_publication(self, _membership, create_deployment):
        create_deployment.return_value = {
            "id": "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
            "customer_id": CUSTOMER_ID,
            "site_id": SITE_ID,
            "domain_id": None,
            "artifact_sha256": "a" * 64,
            "artifact_size_bytes": 4096,
            "status": "requested",
            "idempotency_key": "release-2026-12-20",
            "execution_enabled": True,
        }
        response = self.client.post(
            f"/api/v1/customers/{CUSTOMER_ID}/deployments",
            headers={"Idempotency-Key": "release-2026-12-20"},
            json={
                "site_id": SITE_ID,
                "artifact_sha256": "a" * 64,
                "artifact_size_bytes": 4096,
            },
        )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["status"], "requested")
        self.assertTrue(response.json()["execution_enabled"])
        create_deployment.assert_called_once()

    def test_deployment_requires_idempotency_key(self):
        response = self.client.post(
            f"/api/v1/customers/{CUSTOMER_ID}/deployments",
            json={
                "site_id": SITE_ID,
                "artifact_sha256": "a" * 64,
                "artifact_size_bytes": 4096,
            },
        )
        self.assertEqual(response.status_code, 422)

    def test_invalid_artifact_digest_is_rejected(self):
        response = self.client.post(
            f"/api/v1/customers/{CUSTOMER_ID}/deployments",
            headers={"Idempotency-Key": "release-2026-12-20"},
            json={"site_id": SITE_ID, "artifact_sha256": "not-a-digest", "artifact_size_bytes": 4096},
        )
        self.assertEqual(response.status_code, 422)

    def test_domain_is_normalized_and_validated(self):
        from app.main import DomainCreateRequest
        payload = DomainCreateRequest(hosting_service_id=SERVICE_ID, fqdn="WWW.Example.COM.")
        self.assertEqual(payload.fqdn, "www.example.com")
        with self.assertRaises(ValueError):
            DomainCreateRequest(hosting_service_id=SERVICE_ID, fqdn="bad_domain")

    def test_platform_reports_static_publication_enabled(self):
        response = self.client.get("/api/v1/platform")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["deployment_request_api_enabled"])
        self.assertTrue(response.json()["deployment_execution_enabled"])
        self.assertTrue(response.json()["static_publication_enabled"])

    @patch("app.main.create_rollback_record")
    @patch("app.main.customer_membership", return_value=("developer", "Example Ltd"))
    def test_developer_can_request_rollback(self, _membership, create_rollback):
        create_rollback.return_value = {
            "id": "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
            "customer_id": CUSTOMER_ID,
            "site_id": SITE_ID,
            "status": "validated",
            "publication_action": "rollback",
            "rollback_target_id": "ffffffff-ffff-4fff-8fff-ffffffffffff",
        }
        response = self.client.post(
            f"/api/v1/customers/{CUSTOMER_ID}/deployments/ffffffff-ffff-4fff-8fff-ffffffffffff/rollback",
            headers={"Idempotency-Key": "rollback-release-01"},
        )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["publication_action"], "rollback")
        create_rollback.assert_called_once()

    @patch("app.main.create_rollback_record")
    @patch("app.main.customer_membership", return_value=("viewer", "Example Ltd"))
    def test_viewer_cannot_request_rollback(self, _membership, create_rollback):
        response = self.client.post(
            f"/api/v1/customers/{CUSTOMER_ID}/deployments/ffffffff-ffff-4fff-8fff-ffffffffffff/rollback",
            headers={"Idempotency-Key": "rollback-release-01"},
        )
        self.assertEqual(response.status_code, 403)
        create_rollback.assert_not_called()


if __name__ == "__main__":
    unittest.main()
