"""Password reset email delivery tests."""
import os
import unittest
from unittest.mock import MagicMock, patch

from app.email_delivery import send_password_reset_email


class PasswordResetEmailTests(unittest.TestCase):
    def test_reset_token_is_delivered_only_in_url_fragment(self):
        env = {
            "PICHO_EMAIL_SMTP_HOST":"smtp.example.test",
            "PICHO_EMAIL_FROM":"noreply@example.test",
            "PICHO_PUBLIC_BASE_URL":"https://hosting.example.test/",
            "PICHO_EMAIL_SMTP_PORT":"587",
            "PICHO_EMAIL_SMTP_STARTTLS":"true",
            "PICHO_EMAIL_SMTP_SSL":"false",
            "PICHO_EMAIL_SMTP_USERNAME":"",
            "PICHO_EMAIL_SMTP_PASSWORD":"",
        }
        client = MagicMock()
        with patch.dict(os.environ, env), patch("app.email_delivery.smtplib.SMTP") as smtp:
            smtp.return_value.__enter__.return_value = client
            send_password_reset_email("customer@example.test", "random-secret-token")
        message = client.send_message.call_args.args[0]
        body = message.get_content()
        self.assertIn("https://hosting.example.test/api/v1/customers/password-reset#token=random-secret-token", body)
        self.assertNotIn("?token=random-secret-token", body)
        self.assertIn("within 30 minutes", body)
        self.assertIn("all existing sessions will be signed out", body)
        client.starttls.assert_called_once_with()

    def test_insecure_http_reset_base_url_is_rejected(self):
        with patch.dict(os.environ, {
            "PICHO_EMAIL_SMTP_HOST":"smtp.example.test",
            "PICHO_EMAIL_FROM":"noreply@example.test",
            "PICHO_PUBLIC_BASE_URL":"http://hosting.example.test",
        }):
            with self.assertRaises(RuntimeError):
                send_password_reset_email("customer@example.test", "random-secret-token")

    def test_missing_reset_email_configuration_fails_closed(self):
        with patch.dict(os.environ, {
            "PICHO_EMAIL_SMTP_HOST":"",
            "PICHO_EMAIL_FROM":"",
            "PICHO_PUBLIC_BASE_URL":"",
        }):
            with self.assertRaises(RuntimeError):
                send_password_reset_email("customer@example.test", "random-secret-token")


if __name__ == "__main__":
    unittest.main()
