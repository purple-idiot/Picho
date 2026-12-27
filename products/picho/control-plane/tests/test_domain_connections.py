import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.auth import issue_access_token
from app.domain_connections import create_domain_connection, list_domain_connections
from app.main import app


class DomainConnectionApiTests(unittest.TestCase):
    def setUp(self):
        self.validation = patch("app.auth.validate_session")
        self.validation.start()
        self.client = TestClient(app)
        self.tenant_id = str(uuid4())
        token = issue_access_token(
            "customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=self.tenant_id,
        )
        self.headers = {"Authorization": "Bearer " + token}

    def tearDown(self):
        self.client.close()
        self.validation.stop()

    @patch("app.domain_connections.create_domain_connection")
    def test_customer_can_register_ns_connection(self, create):
        create.return_value = {"hostname": "example.com", "connection_type": "ns",
                               "status": "pending_zone_provisioning", "verification_token": None}
        response = self.client.post("/api/v1/customer/domain-connections",
            headers=self.headers, json={"hostname": "Example.com", "connection_type": "ns"})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["status"], "pending_zone_provisioning")
        create.assert_called_once_with(self.tenant_id, "Example.com", "ns", None)

    @patch("app.domain_connections.create_domain_connection")
    def test_customer_can_register_txt_connection(self, create):
        create.return_value = {"hostname": "example.com", "connection_type": "txt",
                               "status": "pending_txt_verification", "verification_token": "picho-verify:test"}
        response = self.client.post("/api/v1/customer/domain-connections",
            headers=self.headers, json={"hostname": "example.com", "connection_type": "txt"})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["status"], "pending_txt_verification")

    def test_registration_requires_customer_identity(self):
        self.assertEqual(self.client.post("/api/v1/customer/domain-connections",
            json={"hostname": "example.com", "connection_type": "txt"}).status_code, 401)

    def test_invalid_connection_type_is_rejected(self):
        response = self.client.post("/api/v1/customer/domain-connections",
            headers=self.headers, json={"hostname": "example.com", "connection_type": "cloudflare"})
        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
