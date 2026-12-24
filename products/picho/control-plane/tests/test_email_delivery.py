"""Mock-transport tests for Picho SMTP delivery.

These tests exercise message construction, TLS selection and authentication
without requiring a company domain or an external SMTP relay.
"""
import os
import unittest
from email.message import EmailMessage
from unittest.mock import MagicMock, patch

from app.email_delivery import send_support_notification, send_verification_email


class EmailDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "PICHO_EMAIL_SMTP_HOST": "smtp.test.invalid",
            "PICHO_EMAIL_SMTP_PORT": "587",
            "PICHO_EMAIL_SMTP_USERNAME": "picho-test",
            "PICHO_EMAIL_SMTP_PASSWORD": "test-secret",
            "PICHO_EMAIL_SMTP_SSL": "false",
            "PICHO_EMAIL_SMTP_STARTTLS": "true",
            "PICHO_EMAIL_FROM": "Picho Test <no-reply@example.test>",
            "PICHO_PUBLIC_BASE_URL": "https://console.example.test",
        }, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.smtp = MagicMock()
        self.smtp.__enter__.return_value = self.smtp
        self.smtp.__exit__.return_value = False

    @patch("app.email_delivery.smtplib.SMTP")
    def test_verification_email_uses_starttls_auth_and_fragment_token(self, smtp_class):
        smtp_class.return_value = self.smtp

        send_verification_email("customer@example.test", "one-time-token")

        smtp_class.assert_called_once_with("smtp.test.invalid", 587, timeout=10)
        self.smtp.starttls.assert_called_once_with()
        self.smtp.login.assert_called_once_with("picho-test", "test-secret")
        self.smtp.send_message.assert_called_once()
        message = self.smtp.send_message.call_args.args[0]
        self.assertIsInstance(message, EmailMessage)
        self.assertEqual(message["To"], "customer@example.test")
        self.assertEqual(message["From"], "Picho Test <no-reply@example.test>")
        self.assertIn(
            "https://console.example.test/api/v1/customers/verify-email#token=one-time-token",
            message.get_content(),
        )

    @patch("app.email_delivery.smtplib.SMTP_SSL")
    def test_support_notification_uses_implicit_tls_and_auth(self, smtp_ssl_class):
        os.environ["PICHO_EMAIL_SMTP_SSL"] = "true"
        os.environ["PICHO_EMAIL_SMTP_STARTTLS"] = "false"
        smtp_ssl_class.return_value = self.smtp

        send_support_notification(
            "support@example.test", "Picho support alert", "Ticket metadata only."
        )

        smtp_ssl_class.assert_called_once_with("smtp.test.invalid", 587, timeout=10)
        self.smtp.starttls.assert_not_called()
        self.smtp.login.assert_called_once_with("picho-test", "test-secret")
        self.smtp.send_message.assert_called_once()
        message = self.smtp.send_message.call_args.args[0]
        self.assertEqual(message["To"], "support@example.test")
        self.assertEqual(message["Subject"], "Picho support alert")
        self.assertEqual(message.get_content(), "Ticket metadata only.\n")

    @patch("app.email_delivery.smtplib.SMTP")
    def test_support_notification_allows_relay_without_smtp_auth(self, smtp_class):
        os.environ["PICHO_EMAIL_SMTP_USERNAME"] = ""
        smtp_class.return_value = self.smtp

        send_support_notification("support@example.test", "Subject", "Body")

        self.smtp.login.assert_not_called()
        self.smtp.starttls.assert_called_once_with()
        self.smtp.send_message.assert_called_once()

    @patch("app.email_delivery.smtplib.SMTP")
    def test_verification_email_fails_closed_without_required_configuration(self, smtp_class):
        os.environ["PICHO_EMAIL_SMTP_HOST"] = ""
        with self.assertRaisesRegex(RuntimeError, "customer_email_delivery_not_configured"):
            send_verification_email("customer@example.test", "one-time-token")
        smtp_class.assert_not_called()

    @patch("app.email_delivery.smtplib.SMTP")
    def test_support_notification_fails_closed_without_required_configuration(self, smtp_class):
        os.environ["PICHO_EMAIL_FROM"] = ""
        with self.assertRaisesRegex(RuntimeError, "customer_email_delivery_not_configured"):
            send_support_notification("support@example.test", "Subject", "Body")
        smtp_class.assert_not_called()


if __name__ == "__main__":
    unittest.main()
