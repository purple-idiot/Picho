import os
import unittest
from unittest.mock import patch

from app.security import _key_hash


class RateLimitKeyTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {
            "PICHO_AUTH_SECRET": "test-only-secret-with-at-least-32-bytes"
        })
        self.environment.start()

    def tearDown(self):
        self.environment.stop()

    def test_rate_limit_key_is_deterministic_and_case_normalized(self):
        first = _key_hash("login_email", "User@Example.test")
        second = _key_hash("login_email", "user@example.test")
        self.assertEqual(first, second)
        self.assertEqual(len(first), 64)

    def test_rate_limit_key_does_not_contain_identity(self):
        key = _key_hash("login_email", "private-user@example.test")
        self.assertNotIn("private-user", key)
        self.assertNotIn("@example.test", key)

    def test_rate_limit_key_is_scoped(self):
        email_key = _key_hash("login_email", "same-value")
        ip_key = _key_hash("login_ip", "same-value")
        self.assertNotEqual(email_key, ip_key)

    def test_missing_signing_secret_fails_closed(self):
        with patch.dict(os.environ, {"PICHO_AUTH_SECRET": ""}):
            with self.assertRaises(RuntimeError):
                _key_hash("login_email", "user@example.test")



    def test_password_reset_rate_limit_is_scoped_by_ip_email_and_pair(self):
        from app.security import enforce_password_reset_rate_limit
        from fastapi import Request
        request = Request({
            "type":"http", "method":"POST", "path":"/",
            "headers":[], "client":("203.0.113.20", 4567),
        })
        with patch("app.security.consume_rate_limit", return_value=(1, None)) as consume:
            enforce_password_reset_rate_limit(request, "Person@Example.test")
        self.assertEqual(
            [call.args[:2] for call in consume.call_args_list],
            [
                ("password_reset_ip", "203.0.113.20"),
                ("password_reset_email", "person@example.test"),
                ("password_reset_pair", "203.0.113.20|person@example.test"),
            ],
        )

    def test_password_reset_rate_limit_returns_retry_after(self):
        from datetime import datetime, timedelta, timezone
        from fastapi import HTTPException, Request
        from app.security import enforce_password_reset_rate_limit
        request = Request({
            "type":"http", "method":"POST", "path":"/",
            "headers":[], "client":("203.0.113.20", 4567),
        })
        reset_at = datetime.now(timezone.utc) + timedelta(seconds=60)
        with patch("app.security.consume_rate_limit", return_value=(6, reset_at)):
            with self.assertRaises(HTTPException) as caught:
                enforce_password_reset_rate_limit(request, "person@example.test")
        self.assertEqual(caught.exception.status_code, 429)
        self.assertIn("Retry-After", caught.exception.headers)


    def test_mfa_challenge_rate_limit_is_scoped_by_ip_and_identity(self):
        from app.security import enforce_mfa_challenge_rate_limit
        from fastapi import Request
        request = Request({
            "type":"http", "method":"POST", "path":"/",
            "headers":[], "client":("203.0.113.25", 1234),
        })
        with patch("app.security.consume_rate_limit", return_value=(1, None)) as consume:
            enforce_mfa_challenge_rate_limit(request, "Operator@Example.test")
        self.assertEqual(
            [call.args[:2] for call in consume.call_args_list],
            [
                ("mfa_challenge_ip", "203.0.113.25"),
                ("mfa_challenge_identity", "operator@example.test"),
            ],
        )

    def test_mfa_challenge_rate_limit_rejects_excessive_guesses(self):
        from datetime import datetime, timedelta, timezone
        from fastapi import HTTPException, Request
        from app.security import enforce_mfa_challenge_rate_limit
        request = Request({
            "type":"http", "method":"POST", "path":"/",
            "headers":[], "client":("203.0.113.25", 1234),
        })
        reset_at = datetime.now(timezone.utc) + timedelta(seconds=60)
        with patch("app.security.consume_rate_limit", return_value=(9, reset_at)):
            with self.assertRaises(HTTPException) as caught:
                enforce_mfa_challenge_rate_limit(request, "operator@example.test")
        self.assertEqual(caught.exception.status_code, 429)
        self.assertEqual(caught.exception.detail, "too_many_mfa_attempts")

if __name__ == "__main__":
    unittest.main()
