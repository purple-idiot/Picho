"""TOTP algorithm and encrypted-secret unit tests."""
import os
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from app.mfa import (
    _decrypt_secret, _encrypt_secret, generate_totp_secret,
    matching_totp_step, totp_code, verify_totp,
)


class TotpTests(unittest.TestCase):
    def test_generated_totp_secret_round_trips_and_is_valid_base32(self):
        secret = generate_totp_secret()
        self.assertEqual(len(secret), 32)
        self.assertTrue(verify_totp(secret, totp_code(secret, at=1_700_000_000), at=1_700_000_000))

    def test_totp_accepts_one_step_clock_skew(self):
        secret = generate_totp_secret()
        now = 1_700_000_000
        self.assertTrue(verify_totp(secret, totp_code(secret, at=now - 30), at=now))
        self.assertTrue(verify_totp(secret, totp_code(secret, at=now + 30), at=now))
        self.assertFalse(verify_totp(secret, "not-a-code", at=now))

    def test_matching_step_is_reported_for_replay_protection(self):
        secret = generate_totp_secret()
        now = 1_700_000_000
        code = totp_code(secret, at=now)
        self.assertEqual(matching_totp_step(secret, code, at=now), int(now // 30))

    def test_totp_matches_rfc_6238_sha1_six_digit_vector(self):
        secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
        self.assertEqual(totp_code(secret, at=59), "287082")

    def test_totp_secret_is_encrypted_and_requires_separate_key(self):
        with patch.dict(os.environ, {
            "PICHO_MFA_ENCRYPTION_SECRET":"test-only-mfa-encryption-secret-32-bytes",
        }):
            encrypted = _encrypt_secret("JBSWY3DPEHPK3PXP")
            self.assertNotIn("JBSWY3DPEHPK3PXP", encrypted)
            self.assertEqual(_decrypt_secret(encrypted), "JBSWY3DPEHPK3PXP")
        with patch.dict(os.environ, {"PICHO_MFA_ENCRYPTION_SECRET":""}):
            with self.assertRaises(HTTPException):
                _encrypt_secret("JBSWY3DPEHPK3PXP")


if __name__ == "__main__":
    unittest.main()
