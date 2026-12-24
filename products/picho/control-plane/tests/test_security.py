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


if __name__ == "__main__":
    unittest.main()
