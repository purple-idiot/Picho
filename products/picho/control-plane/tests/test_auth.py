import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.auth import issue_access_token, verify_access_token
from app.main import app


class PichoAuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(
            os.environ,
            {
                "PICHO_BOOTSTRAP_EMAIL": "operator@example.test",
                "PICHO_BOOTSTRAP_PASSWORD": "a-long-test-password",
                "PICHO_AUTH_SECRET": "test-only-secret-with-at-least-32-bytes",
            },
        )
        self.environment.start()
        self.rate_limit = patch("app.main.enforce_login_rate_limit")
        self.rate_limit.start()
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.rate_limit.stop()
        self.environment.stop()

    def test_login_returns_short_lived_bearer_token(self):
        response = self.client.post(
            "/api/v1/auth/token",
            json={"email": "OPERATOR@example.test", "password": "a-long-test-password"},
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["token_type"], "bearer")
        self.assertEqual(payload["expires_in"], 3600)
        self.assertTrue(payload["access_token"])

    def test_invalid_credentials_are_rejected(self):
        response = self.client.post(
            "/api/v1/auth/token",
            json={"email": "operator@example.test", "password": "wrong-password"},
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["detail"], "invalid_credentials")

    def test_identity_endpoint_requires_bearer_token(self):
        response = self.client.get("/api/v1/auth/me")
        self.assertEqual(response.status_code, 401)

    def test_valid_token_returns_operator_identity(self):
        login = self.client.post(
            "/api/v1/auth/token",
            json={"email": "operator@example.test", "password": "a-long-test-password"},
        )
        token = login.json()["access_token"]
        response = self.client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"email": "operator@example.test", "role": "operator"})

    def test_tampered_token_is_rejected(self):
        token = issue_access_token(
            "operator@example.test", "operator", "test-only-secret-with-at-least-32-bytes"
        )
        with self.assertRaises(Exception):
            verify_access_token(token + "x", "test-only-secret-with-at-least-32-bytes")

    def test_expired_token_is_rejected(self):
        token = issue_access_token(
            "operator@example.test",
            "operator",
            "test-only-secret-with-at-least-32-bytes",
            now=100,
        )
        with self.assertRaises(Exception):
            verify_access_token(token, "test-only-secret-with-at-least-32-bytes", now=3700)

    def test_missing_auth_configuration_fails_closed(self):
        with patch.dict(os.environ, {"PICHO_AUTH_SECRET": ""}):
            response = self.client.post(
                "/api/v1/auth/token",
                json={"email": "operator@example.test", "password": "a-long-test-password"},
            )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"], "authentication_not_configured")


if __name__ == "__main__":
    unittest.main()
