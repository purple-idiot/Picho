import unittest

from app.domain_activation import evaluate_activation


class DomainActivationTests(unittest.TestCase):
    def test_pending_when_cloudflare_zone_is_not_active(self):
        self.assertEqual(
            evaluate_activation("pending", ["ns1.example.test"], [], False),
            ("awaiting_nameserver_delegation", "cloudflare_zone_not_active"),
        )

    def test_pending_when_public_delegation_does_not_match(self):
        self.assertEqual(
            evaluate_activation("active", ["ns1.example.test", "ns2.example.test"],
                                ["ns1.example.test"], False),
            ("awaiting_nameserver_delegation", "nameserver_delegation_pending"),
        )

    def test_pending_when_authoritative_response_is_missing(self):
        self.assertEqual(
            evaluate_activation("active", ["ns1.example.test"], ["ns1.example.test"], False),
            ("awaiting_nameserver_delegation", "authoritative_dns_response_pending"),
        )

    def test_active_only_after_all_checks_pass(self):
        self.assertEqual(
            evaluate_activation("active", ["NS1.Example.Test."],
                                ["ns1.example.test"], True),
            ("active", None),
        )

    def test_failed_when_cloudflare_zone_is_deleted_or_moved(self):
        for provider_status in ("deleted", "moved"):
            self.assertEqual(
                evaluate_activation(provider_status, ["ns1.example.test"],
                                    ["ns1.example.test"], True),
                ("failed", "cloudflare_zone_" + provider_status),
            )


if __name__ == "__main__":
    unittest.main()

class CustomerNameserverVerificationApiTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        from app.auth import issue_access_token
        from app.main import app
        self.validation = patch("app.auth.validate_session")
        self.validation.start()
        self.client = TestClient(app)
        self.tenant_id = "b2c2a1e1-9e61-4c33-88df-8c1e8f3e7e91"
        token = issue_access_token(
            "customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=self.tenant_id,
        )
        self.headers = {"Authorization": "Bearer " + token}

    def tearDown(self):
        self.client.close()
        self.validation.stop()

    def test_customer_can_verify_only_its_nameserver_delegation(self):
        from unittest.mock import patch
        from uuid import uuid4
        connection_id = uuid4()
        expected = {
            "id": str(connection_id), "hostname": "example.test",
            "status": "active", "assigned_nameservers": ["ns1.example.test", "ns2.example.test"],
            "observed_nameservers": ["ns1.example.test", "ns2.example.test"],
            "authoritative_soa": True, "activation_error": None,
        }
        with patch("app.domain_activation.check_domain_activation", return_value=expected) as check:
            response = self.client.post(
                f"/api/v1/customer/domain-connections/{connection_id}/verify-nameservers",
                headers=self.headers,
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "active")
        check.assert_called_once_with(connection_id, self.tenant_id)

    def test_customer_nameserver_verification_requires_customer_identity(self):
        from uuid import uuid4
        response = self.client.post(
            f"/api/v1/customer/domain-connections/{uuid4()}/verify-nameservers"
        )
        self.assertEqual(response.status_code, 401)

