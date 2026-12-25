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
        self.mfa_check = patch("app.main.mfa_is_enabled", return_value=False)
        self.mfa_check.start()
        self.mfa_challenge_registration = patch("app.main.register_mfa_challenge")
        self.mfa_challenge_registration.start()
        self.session_validation = patch("app.auth.validate_session")
        self.session_validation.start()
        self.session_creation_patch = patch("app.main.create_session", return_value="00000000-0000-4000-8000-000000000001")
        self.session_creation = self.session_creation_patch.start()
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.rate_limit.stop()
        self.mfa_check.stop()
        self.mfa_challenge_registration.stop()
        self.session_validation.stop()
        self.session_creation_patch.stop()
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

    def test_unified_login_resolves_operator_from_credentials(self):
        response = self.client.post("/api/v1/auth/login", json={
            "email": "operator@example.test", "password": "a-long-test-password",
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["role"], "operator")
        self.assertTrue(response.json()["access_token"])

    @patch("app.main.authenticate_customer", return_value={
        "sub": "customer@example.test", "role": "customer",
        "tenant_id": "00000000-0000-4000-8000-000000000099",
        "email_verified": True, "account_status": "active",
    })
    def test_unified_login_resolves_customer_from_credentials(self, authenticate_customer):
        response = self.client.post("/api/v1/auth/login", json={
            "email": "customer@example.test", "password": "customer-password",
        })
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        self.assertEqual(payload["role"], "customer")
        identity = verify_access_token(
            payload["access_token"], "test-only-secret-with-at-least-32-bytes"
        )
        self.assertEqual(identity["role"], "customer")
        self.assertEqual(identity["tenant_id"], "00000000-0000-4000-8000-000000000099")
        authenticate_customer.assert_called_once_with("customer@example.test", "customer-password")

    @patch("app.main.mfa_is_enabled", return_value=True)
    def test_operator_login_returns_challenge_without_creating_session(self, mfa_enabled):
        response = self.client.post("/api/v1/auth/token", json={
            "email":"operator@example.test","password":"a-long-test-password"})
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["mfa_required"])
        self.assertIn("challenge_token", payload)
        self.assertNotIn("access_token", payload)
        challenge = verify_access_token(payload["challenge_token"], "test-only-secret-with-at-least-32-bytes")
        self.assertEqual(challenge["purpose"], "mfa_challenge")
        self.assertEqual(payload["expires_in"], 300)
        self.session_creation.assert_not_called()

    @patch("app.main.verify_mfa_factor", return_value=True)
    @patch("app.main.enforce_mfa_challenge_rate_limit")
    @patch("app.main.mfa_is_enabled", return_value=True)
    def test_mfa_challenge_issues_persistent_session_after_factor(
        self, mfa_enabled, rate_limit, verify_factor
    ):
        login = self.client.post("/api/v1/auth/token", json={
            "email":"operator@example.test","password":"a-long-test-password"})
        challenge = login.json()["challenge_token"]
        response = self.client.post("/api/v1/auth/mfa/challenge", json={
            "challenge_token":challenge,"code":"123456"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["access_token"])
        self.session_creation.assert_called_once()
        verify_factor.assert_called_once()

    @patch("app.main.mfa_is_enabled", return_value=True)
    def test_mfa_challenge_token_cannot_access_protected_routes(self, mfa_enabled):
        login = self.client.post("/api/v1/auth/token", json={
            "email":"operator@example.test","password":"a-long-test-password"})
        response = self.client.get("/api/v1/auth/me", headers={
            "Authorization":"Bearer "+login.json()["challenge_token"]})
        self.assertEqual(response.status_code, 401)

    @patch("app.main.begin_mfa_enrollment", return_value={
        "secret":"JBSWY3DPEHPK3PXP","provisioning_uri":"otpauth://totp/Picho"
    })
    @patch("app.main.enforce_mfa_challenge_rate_limit")
    def test_operator_mfa_enrollment_requires_password_reauthentication(self, rate_limit, begin):
        login = self.client.post("/api/v1/auth/token",json={
            "email":"operator@example.test","password":"a-long-test-password"})
        headers={"Authorization":"Bearer "+login.json()["access_token"]}
        response=self.client.post("/api/v1/auth/mfa/enroll",headers=headers,json={
            "current_password":"a-long-test-password"})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.headers["cache-control"],"no-store")
        begin.assert_called_once()
        denied=self.client.post("/api/v1/auth/mfa/enroll",headers=headers,json={
            "current_password":"wrong-password"})
        self.assertEqual(denied.status_code,401,denied.text)

    def test_mfa_challenge_token_expires_after_five_minutes(self):
        secret = "test-only-secret-with-at-least-32-bytes"
        token = issue_access_token(
            "operator@example.test", "operator", secret, now=100,
            ttl_seconds=300, purpose="mfa_challenge",
        )
        with self.assertRaises(Exception):
            verify_access_token(token, secret, now=400)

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
