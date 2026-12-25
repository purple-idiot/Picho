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
        self.session_validation = patch("app.auth.validate_session")
        self.session_validation.start()
        self.session_creation = patch("app.main.create_session", return_value="00000000-0000-4000-8000-000000000001")
        self.session_creation.start()
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.rate_limit.stop()
        self.session_validation.stop()
        self.session_creation.stop()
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
        self.assertTrue(payload["access_token"] and verify_access_token(payload["access_token"], "test-only-secret-with-at-least-32-bytes").get("sid"))
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["pragma"], "no-cache")

    def test_invalid_credentials_are_rejected(self):
        response = self.client.post(
            "/api/v1/auth/token",
            json={"email": "operator@example.test", "password": "wrong-password"},
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["detail"], "invalid_credentials")

    @patch("app.main.revoke_session", return_value=True)
    def test_logout_revokes_current_session(self, revoke):
        login = self.client.post("/api/v1/auth/token", json={
            "email": "operator@example.test", "password": "a-long-test-password",
        })
        token = login.json()["access_token"]
        response = self.client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "logged_out"})
        revoke.assert_called_once()

    @patch("app.main.revoke_all_sessions", return_value=3)
    def test_logout_all_revokes_every_session(self, revoke):
        login = self.client.post("/api/v1/auth/token", json={
            "email": "operator@example.test", "password": "a-long-test-password",
        })
        token = login.json()["access_token"]
        response = self.client.post("/api/v1/auth/logout-all", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "logged_out", "revoked_sessions": 3})
        revoke.assert_called_once()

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

    def test_token_with_extended_lifetime_is_rejected(self):
        import base64
        import hashlib
        import hmac
        import json
        secret = "test-only-secret-with-at-least-32-bytes"
        payload = {
            "iss": "picho-control-plane", "sub": "operator@example.test",
            "role": "operator", "iat": 100, "exp": 7300,
        }
        body = base64.urlsafe_b64encode(
            json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
        ).rstrip(b"=").decode()
        signature = hmac.new(secret.encode(), body.encode("ascii"), hashlib.sha256).digest()
        token = body + "." + base64.urlsafe_b64encode(signature).rstrip(b"=").decode()
        with self.assertRaises(Exception):
            verify_access_token(token, secret, now=101)

    def test_malformed_base64_token_is_rejected(self):
        with self.assertRaises(Exception):
            verify_access_token("not-valid-base64!.signature", "test-only-secret-with-at-least-32-bytes")

    def test_oversized_token_is_rejected(self):
        with self.assertRaises(Exception):
            verify_access_token("a" * 8193, "test-only-secret-with-at-least-32-bytes")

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
