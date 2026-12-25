"""Unit tests for Picho authentication security primitives."""
import os
import unittest
from unittest.mock import patch
from app.security import create_access_token,decode_access_token,hash_password,verify_password

class PasswordSecurityTests(unittest.TestCase):
    def test_hash_and_verify(self):
        password="a-long-test-password-123"
        encoded=hash_password(password)
        self.assertNotEqual(encoded,password)
        self.assertTrue(verify_password(password,encoded))
        self.assertFalse(verify_password("incorrect-password",encoded))
    def test_short_password_is_rejected(self):
        with self.assertRaises(ValueError):
            hash_password("too-short")

class TokenSecurityTests(unittest.TestCase):
    def test_access_token_round_trip(self):
        with patch.dict(os.environ,{"PICHO_JWT_SECRET":"x"*48}):
            token=create_access_token(subject="user-123",roles=["owner","admin"],customer_id="customer-456")
            claims=decode_access_token(token)
        self.assertEqual(claims["sub"],"user-123")
        self.assertEqual(claims["customer_id"],"customer-456")
        self.assertEqual(claims["roles"],["owner","admin"])
    def test_weak_secret_fails_closed(self):
        with patch.dict(os.environ,{"PICHO_JWT_SECRET":"short"}):
            with self.assertRaises(RuntimeError):
                create_access_token(subject="user-123",roles=["owner"])
    def test_unknown_role_is_rejected(self):
        with patch.dict(os.environ,{"PICHO_JWT_SECRET":"x"*48}):
            with self.assertRaises(ValueError):
                create_access_token(subject="user-123",roles=["root"])

if __name__=="__main__":
    unittest.main()
