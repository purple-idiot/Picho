import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.auth import issue_access_token
from app.domain_connections import (
    create_domain_connection, list_domain_connections, txt_challenge_matches,
)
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


    @patch("app.domain_connections.get_txt_domain_dns_instructions")
    def test_customer_can_read_external_txt_dns_instructions(self, instructions):
        connection_id = uuid4()
        instructions.return_value = {
            "id": str(connection_id), "domain": "example.com",
            "connection_type": "txt", "record_type": "TXT",
            "record_name": "_picho-verification.example.com",
            "record_value": "picho-verify:challenge",
            "dns_management": "external_customer_managed",
            "picho_dns_writes": False,
        }
        response = self.client.get(
            f"/api/v1/customer/domain-connections/{connection_id}/dns-instructions",
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["record_type"], "TXT")
        self.assertFalse(response.json()["picho_dns_writes"])
        instructions.assert_called_once_with(self.tenant_id, connection_id)

    @patch("app.domain_connections.verify_txt_domain_connection")
    def test_customer_can_request_external_txt_verification(self, verify):
        connection_id = uuid4()
        verify.return_value = {
            "id": str(connection_id), "domain": "example.com",
            "connection_type": "txt", "status": "active", "verified": True,
        }
        response = self.client.post(
            f"/api/v1/customer/domain-connections/{connection_id}/verify",
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["verified"])
        verify.assert_called_once_with(self.tenant_id, connection_id)

    def test_txt_challenge_requires_exact_value(self):
        self.assertTrue(txt_challenge_matches(
            "picho-verify:challenge", ["other=value", "picho-verify:challenge"]
        ))
        self.assertFalse(txt_challenge_matches(
            "picho-verify:challenge", ["prefix-picho-verify:challenge"]
        ))
        self.assertFalse(txt_challenge_matches("picho-verify:challenge", []))

    def test_txt_dns_routes_require_customer_identity(self):
        connection_id = uuid4()
        self.assertEqual(self.client.get(
            f"/api/v1/customer/domain-connections/{connection_id}/dns-instructions"
        ).status_code, 401)
        self.assertEqual(self.client.post(
            f"/api/v1/customer/domain-connections/{connection_id}/verify"
        ).status_code, 401)


if __name__ == "__main__":
    unittest.main()
