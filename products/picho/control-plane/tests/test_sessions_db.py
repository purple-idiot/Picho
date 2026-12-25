"""PH-12 persistent session integration tests."""
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.auth import issue_access_token
from app.main import app
from app.sessions import create_session, validate_session, _connect, _session_hash


SECRET = "picho-session-integration-secret-with-32-bytes"


@unittest.skipUnless(
    os.getenv("PICHO_RUN_DB_INTEGRATION") == "1",
    "requires dedicated PostgreSQL integration job",
)
class PersistentSessionPostgresTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"PICHO_AUTH_SECRET": SECRET})
        self.env.start()
        self.client = TestClient(app)
        self.identity = {"sub": "session-test@example.test", "role": "operator"}
        self.session_id = create_session(self.identity, 3600)
        self.token = issue_access_token(
            self.identity["sub"], self.identity["role"], SECRET,
            session_id=self.session_id,
        )
        self.headers = {"Authorization": "Bearer " + self.token}

    def tearDown(self):
        self.client.close()
        with _connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM picho_auth_sessions WHERE subject=%s AND role='operator'",
                    (self.identity["sub"],),
                )
        self.env.stop()

    def test_logout_revokes_session_immediately(self):
        before = self.client.get("/api/v1/auth/me", headers=self.headers)
        self.assertEqual(before.status_code, 200, before.text)
        logout = self.client.post("/api/v1/auth/logout", headers=self.headers)
        self.assertEqual(logout.status_code, 200, logout.text)
        after = self.client.get("/api/v1/auth/me", headers=self.headers)
        self.assertEqual(after.status_code, 401, after.text)
        self.assertEqual(after.json()["detail"], "session_invalid_or_revoked")

    def test_logout_all_revokes_all_sessions_for_identity(self):
        second_id = create_session(self.identity, 3600)
        second_token = issue_access_token(
            self.identity["sub"], self.identity["role"], SECRET,
            session_id=second_id,
        )
        logout = self.client.post("/api/v1/auth/logout-all", headers=self.headers)
        self.assertEqual(logout.status_code, 200, logout.text)
        self.assertGreaterEqual(logout.json()["revoked_sessions"], 2)
        self.assertEqual(self.client.get("/api/v1/auth/me", headers=self.headers).status_code, 401)
        self.assertEqual(self.client.get(
            "/api/v1/auth/me", headers={"Authorization": "Bearer " + second_token}
        ).status_code, 401)


    def test_session_inventory_identifies_current_and_revokes_other_session(self):
        second_id = create_session(self.identity, 3600, user_agent="Picho Test Browser/1.0")
        response = self.client.get("/api/v1/auth/sessions", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        sessions = response.json()["sessions"]
        self.assertEqual(len(sessions), 2)
        current = next(item for item in sessions if item["is_current"])
        other = next(item for item in sessions if not item["is_current"])
        self.assertEqual(current["session_id"], self.session_id)
        self.assertEqual(other["session_id"], second_id)
        self.assertEqual(other["user_agent"], "Picho Test Browser/1.0")
        self.assertTrue(other["can_revoke"])
        self.assertNotIn("session_hash", current)

        revoked = self.client.delete(f"/api/v1/auth/sessions/{second_id}", headers=self.headers)
        self.assertEqual(revoked.status_code, 200, revoked.text)
        after = self.client.get("/api/v1/auth/sessions", headers=self.headers)
        self.assertEqual(len(after.json()["sessions"]), 1)
        self.assertTrue(after.json()["sessions"][0]["is_current"])

    def test_session_inventory_recognizes_current_legacy_session(self):
        digest = _session_hash(self.session_id)
        with _connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE picho_auth_sessions SET session_id=NULL WHERE session_hash=%s",
                    (digest,),
                )
        response = self.client.get("/api/v1/auth/sessions", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        current = response.json()["sessions"][0]
        self.assertTrue(current["is_current"])
        self.assertTrue(current["legacy"])
        self.assertFalse(current["can_revoke"])

    def test_session_store_failure_fails_closed(self):
        with patch("app.sessions._connect", side_effect=RuntimeError("database offline")):
            with self.assertRaises(Exception) as caught:
                validate_session(self.session_id, self.identity)
        self.assertEqual(getattr(caught.exception, "status_code", None), 503)


if __name__ == "__main__":
    unittest.main()
