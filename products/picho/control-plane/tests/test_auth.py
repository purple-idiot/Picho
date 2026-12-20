"""HTTP authentication and authorization tests; database access is mocked."""
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.main import app
from app.security import hash_password


class AuthenticationRouteTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"PICHO_JWT_SECRET": "t" * 48})
        self.env.start()
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.env.stop()

    @patch("app.main.get_user_by_email", return_value=None)
    def test_login_rejects_unknown_user(self, _lookup):
        response = self.client.post(
            "/api/v1/auth/login",
            json={"email": "nobody@example.com", "password": "not-a-real-password"},
        )
        self.assertEqual(response.status_code, 401)

    @patch("app.main.get_user_roles", return_value=["owner", "viewer"])
    @patch("app.main.get_user_by_email")
    def test_login_returns_short_lived_bearer_token(self, lookup, _roles):
        lookup.return_value = ("user-1", hash_password("correct-horse-battery-123"), True, False)
        response = self.client.post(
            "/api/v1/auth/login",
            json={"email": "owner@example.com", "password": "correct-horse-battery-123"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["token_type"], "bearer")
        self.assertEqual(response.json()["expires_in"], 900)
        self.assertTrue(response.json()["access_token"])

    @patch("app.main.get_user_by_id", return_value=None)
    def test_me_rejects_invalid_token_subject(self, _lookup):
        response = self.client.get(
            "/api/v1/auth/me",
            headers={"Authorization": "Bearer invalid"},
        )
        self.assertEqual(response.status_code, 401)

    @patch("app.main.get_user_by_id")
    def test_me_reloads_active_user_from_database(self, lookup):
        lookup.return_value = ("user-1", "admin@example.com", "Admin", True, True)
        token = self.client.post(
            "/api/v1/auth/login",
            json={"email": "admin@example.com", "password": "correct-horse-battery-123"},
        )
        # Login lookup is patched separately below; this test exercises the auth dependency directly.
        from app.security import create_access_token
        access = create_access_token(subject="user-1", roles=["platform_admin"])
        response = self.client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {access}"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["is_platform_admin"])


if __name__ == "__main__":
    unittest.main()
