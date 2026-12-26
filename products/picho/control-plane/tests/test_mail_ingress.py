import hashlib
import hmac
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient

import app.mail_ingress as ingress


class MailIngressTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name) / "state.sqlite3"
        self.state_patch = patch.object(ingress, "STATE", self.state)
        self.state_patch.start()
        self.env = patch.dict(os.environ, {
            "PICHO_MAIL_INGRESS_SECRET": "test-ingress-secret-with-at-least-32-bytes",
            "PICHO_MAIL_INGRESS_MAX_BYTES": "26214400",
        })
        self.env.start()
        self.client = TestClient(ingress.app)
        self.secret = b"test-ingress-secret-with-at-least-32-bytes"
        self.body = b"From: sender@example.net\r\nTo: user@example.test\r\nSubject: test\r\n\r\nhello\r\n"

    def tearDown(self):
        self.client.close()
        self.env.stop()
        self.state_patch.stop()
        self.temp.cleanup()

    def post(self, body=None, timestamp=None, signature=None):
        body = self.body if body is None else body
        timestamp = str(int(time.time())) if timestamp is None else timestamp
        sender, recipient = "sender@example.net", "user@example.test"
        message_id = "<test-message@example.net>"
        signed = timestamp.encode() + b"\n" + sender.encode() + b"\n" + recipient.encode() + b"\n" + message_id.encode() + b"\n" + body
        signature = hmac.new(self.secret, signed, hashlib.sha256).hexdigest() if signature is None else signature
        return self.client.post("/v1/inbound", content=body, headers={
            "content-type": "application/octet-stream",
            "x-picho-from": sender, "x-picho-to": recipient,
            "x-picho-timestamp": timestamp, "x-picho-message-id": message_id, "x-picho-signature": signature,
        })

    @patch("app.mail_ingress.smtplib.SMTP")
    def test_signed_message_is_queued_to_private_postfix(self, smtp_class):
        smtp = smtp_class.return_value.__enter__.return_value
        smtp.mail.return_value = (250, b"sender ok")
        smtp.rcpt.return_value = (250, b"recipient ok")
        smtp.data.return_value = (250, b"queued")
        response = self.post()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "accepted")
        smtp_class.assert_called_once_with("postfix", 25, timeout=15)
        smtp.data.assert_called_once_with(self.body)

    @patch("app.mail_ingress.smtplib.SMTP")
    def test_duplicate_message_is_not_submitted_twice(self, smtp_class):
        smtp = smtp_class.return_value.__enter__.return_value
        smtp.mail.return_value = (250, b"ok")
        smtp.rcpt.return_value = (250, b"ok")
        smtp.data.return_value = (250, b"queued")
        first = self.post()
        second = self.post()
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.json()["status"], "already_accepted")
        smtp_class.assert_called_once()

    @patch("app.mail_ingress.smtplib.SMTP")
    def test_unknown_mailbox_is_permanently_rejected(self, smtp_class):
        smtp = smtp_class.return_value.__enter__.return_value
        smtp.mail.return_value = (250, b"sender ok")
        smtp.rcpt.return_value = (550, b"unknown recipient")
        response = self.post()
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"], "postfix_recipient_rejected")
        smtp.data.assert_not_called()

    @patch("app.mail_ingress.smtplib.SMTP")
    def test_temporary_postfix_failure_is_retryable(self, smtp_class):
        smtp = smtp_class.return_value.__enter__.return_value
        smtp.mail.return_value = (250, b"sender ok")
        smtp.rcpt.return_value = (451, b"try again")
        response = self.post()
        self.assertEqual(response.status_code, 503)
        smtp.data.assert_not_called()

    def test_bad_signature_is_rejected(self):
        response = self.post(signature="0" * 64)
        self.assertEqual(response.status_code, 401)

    def test_stale_request_is_rejected(self):
        response = self.post(timestamp=str(int(time.time()) - 600))
        self.assertEqual(response.status_code, 401)

    def test_unknown_or_malformed_recipient_is_rejected_before_smtp(self):
        response = self.client.post("/v1/inbound", content=self.body, headers={
            "x-picho-from": "sender@example.net", "x-picho-to": "not-an-address",
            "x-picho-timestamp": str(int(time.time())), "x-picho-signature": "0" * 64,
        })
        self.assertEqual(response.status_code, 400)

    def test_ingress_is_only_exposed_through_signed_worker_path(self):
        root = Path(__file__).resolve().parents[2]
        compose = (root / "deploy" / "compose.yaml").read_text()
        caddy = (root / "deploy" / "Caddyfile").read_text()
        service = compose.split("\n  mail-ingress:\n", 1)[1].split("\n  mail-adapter:\n", 1)[0]
        self.assertIn('profiles: ["mail"]', service)
        self.assertIn("postfix", service)
        self.assertNotIn("\n    ports:", service)
        self.assertIn("mail-ingress:8080", caddy)
        self.assertIn("/__picho/mail-ingress/v1/inbound", caddy)


if __name__ == "__main__":
    unittest.main()
