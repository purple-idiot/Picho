import unittest

from fastapi.testclient import TestClient

from app.domains import normalize_domain
from app.main import app


class DomainValidationTests(unittest.TestCase):
    def test_normalizes_case_and_trailing_dot(self):
        self.assertEqual(normalize_domain("WWW.Example.COM."), "www.example.com")

    def test_rejects_invalid_domain(self):
        for value in ("localhost", "-bad.example", "bad..example", "https://example.com"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    normalize_domain(value)


class LegacyDomainApiRemovalTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()

    def test_legacy_customer_domain_creation_and_verification_routes_are_gone(self):
        # StaticFiles returns 405 for unsupported POST methods on retired paths.
        self.assertEqual(self.client.post(
            "/api/v1/customer/domains",
            json={"hostname": "example.com"},
        ).status_code, 405)
        self.assertEqual(self.client.get(
            "/api/v1/customer/domains",
        ).status_code, 404)
        self.assertEqual(self.client.post(
            "/api/v1/customer/domains/00000000-0000-0000-0000-000000000001/verify",
        ).status_code, 405)

    def test_legacy_admin_domain_registry_route_is_gone(self):
        self.assertEqual(self.client.get("/api/v1/admin/domains").status_code, 404)


if __name__ == "__main__":
    unittest.main()
