import os
import unittest
from unittest.mock import patch
from uuid import uuid4
from fastapi.testclient import TestClient
from app.auth import issue_access_token
from app.main import app

SECRET = "test-only-secret-with-at-least-32-bytes"

class MailApiBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"PICHO_AUTH_SECRET": SECRET, "PICHO_BOOTSTRAP_EMAIL": "operator@example.test", "PICHO_BOOTSTRAP_PASSWORD": "test-only-password"})
        self.env.start()
        self.session_validation = patch("app.auth.validate_session")
        self.session_validation.start()
        self.client = TestClient(app)
        self.tenant = str(uuid4())
        self.customer_headers = {"Authorization":"Bearer " + issue_access_token(
            "mail-customer@example.test","customer",SECRET,tenant_id=self.tenant)}
        self.operator_headers = {"Authorization":"Bearer " + issue_access_token(
            "operator@example.test","operator",SECRET)}

    def tearDown(self):
        self.client.close()
        self.session_validation.stop()
        self.env.stop()

    def test_mail_routes_require_authentication(self):
        response = self.client.get("/api/v1/customer/mail/domains")
        self.assertEqual(response.status_code,401)

    def test_customer_mail_domain_validation_fails_before_database_access(self):
        response = self.client.post("/api/v1/customer/mail/domains",
            headers=self.customer_headers,json={"domain_name":"not a domain"})
        self.assertEqual(response.status_code,422)
        self.assertEqual(response.json()["detail"],"invalid_mail_domain")

    def test_operator_only_mail_overview_rejects_customer(self):
        response = self.client.get("/api/v1/admin/mail/overview",headers=self.customer_headers)
        self.assertEqual(response.status_code,403)

    def test_customer_mailbox_api_rejects_operator(self):
        response = self.client.get("/api/v1/customer/mail/mailboxes",headers=self.operator_headers)
        self.assertEqual(response.status_code,403)

    def test_admin_mailbox_list_rejects_customer(self):
        response=self.client.get("/api/v1/admin/mail/mailboxes",headers=self.customer_headers)
        self.assertEqual(response.status_code,403)

    def test_customer_mail_settings_rejects_operator(self):
        response=self.client.get("/api/v1/customer/mail/settings",headers=self.operator_headers)
        self.assertEqual(response.status_code,403)

    def test_customer_mail_settings_hide_endpoints_when_service_disabled(self):
        with patch.dict(os.environ, {"PICHO_MAIL_SERVICE_ENABLED":"false",
                "PICHO_MAIL_HOSTNAME":"mail.example.test",
                "PICHO_WEBMAIL_HOSTNAME":"webmail.example.test",
                "PICHO_WEBMAIL_URL":"https://webmail.example.test"}):
            response=self.client.get("/api/v1/customer/mail/settings",headers=self.customer_headers)
        self.assertEqual(response.status_code,200)
        self.assertIsNone(response.json()["imap_host"])
        self.assertIsNone(response.json()["smtp_host"])
        self.assertIsNone(response.json()["webmail_url"])
        self.assertFalse(response.json()["webmail_configured"])

    def test_customer_mail_settings_publish_only_matching_https_webmail_url(self):
        valid = {"PICHO_MAIL_SERVICE_ENABLED":"true", "PICHO_MAIL_HOSTNAME":"mail.example.test",
                 "PICHO_WEBMAIL_HOSTNAME":"webmail.example.test",
                 "PICHO_WEBMAIL_URL":"https://webmail.example.test"}
        with patch.dict(os.environ, valid):
            response=self.client.get("/api/v1/customer/mail/settings",headers=self.customer_headers)
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()["webmail_url"],"https://webmail.example.test")
        self.assertTrue(response.json()["webmail_configured"])
        for unsafe_url in ("http://webmail.example.test", "https://attacker.example.test",
                "https://user@webmail.example.test", "https://webmail.example.test/path",
                "https://webmail.example.test/?next=https://attacker.example.test"):
            with self.subTest(url=unsafe_url), patch.dict(os.environ, {**valid, "PICHO_WEBMAIL_URL":unsafe_url}):
                result=self.client.get("/api/v1/customer/mail/settings",headers=self.customer_headers)
                self.assertIsNone(result.json()["webmail_url"])
                self.assertFalse(result.json()["webmail_configured"])

    def test_operator_complaint_and_alert_routes_reject_customer(self):
        complaint = self.client.get("/api/v1/admin/mail/complaints",headers=self.customer_headers)
        alerts = self.client.get("/api/v1/admin/mail/operations/alerts",headers=self.customer_headers)
        self.assertEqual(complaint.status_code,403)
        self.assertEqual(alerts.status_code,403)

    def test_customer_cannot_submit_operator_complaint(self):
        response = self.client.post("/api/v1/admin/mail/complaints",
            headers=self.customer_headers,json={"domain_id":str(uuid4()),"source":"operator_report",
                "category":"abuse","summary":"Test report"})
        self.assertEqual(response.status_code,403)

    def test_mailbox_password_minimum_is_enforced(self):
        response = self.client.post(f"/api/v1/customer/mail/domains/{uuid4()}/mailboxes",
            headers=self.customer_headers,json={"local_part":"info","password":"short"})
        self.assertEqual(response.status_code,422)

    @patch("app.mail_admin.connect")
    def test_mail_domain_reuses_same_tenants_verified_website_domain(self, connect):
        domain_id = uuid4()

        class Cursor:
            def __init__(self):
                self.calls = 0
                self.queries = []
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def execute(self, query, params):
                self.calls += 1
                self.query = query
                self.queries.append(query)
            def fetchone(self):
                if self.calls == 1:
                    return {"verified": 1}
                if self.calls == 2:
                    return {"id": domain_id, "domain_name": "apsire.co.in",
                            "status": "verified", "created_at": "2026-12-26T00:00:00+00:00"}
                return None

        class Connection:
            def __init__(self): self.cursor_value = Cursor()
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def cursor(self): return self.cursor_value

        connection = Connection()
        connect.return_value = connection
        response = self.client.post(
            "/api/v1/customer/mail/domains",
            headers=self.customer_headers,
            json={"domain_name": "APSIRE.CO.IN."},
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["status"], "verified")
        self.assertEqual(connection.cursor_value.calls, 3)
        self.assertIn("picho_domains", connection.cursor_value.queries[0])
        self.assertIn("picho_domain_connections", connection.cursor_value.queries[0])
        self.assertIn("picho_mail_domains", connection.cursor_value.queries[1])

    @patch("app.mail_admin.enqueue_provisioning")
    @patch("app.mail_admin.audit")
    @patch("app.mail_admin.connect")
    def test_repeated_domain_delete_requeues_already_deleting_mailboxes(self, connect, audit, enqueue):
        domain_id = uuid4()
        deleting_mailbox = uuid4()
        pending_mailbox = uuid4()
        alias_id = uuid4()

        class Cursor:
            def __init__(self):
                self.calls = []
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def execute(self, query, params):
                self.calls.append((query, params))
                self.last_query = query
            def fetchone(self):
                return {"id": domain_id, "domain_name": "axra.co.in", "status": "deleting"}
            def fetchall(self):
                if "picho_mail_aliases" in self.last_query:
                    return [{"id": alias_id, "local_part": "sales", "destination": "info@example.net"}]
                return [{"id": deleting_mailbox}, {"id": pending_mailbox}]

        class Connection:
            def __init__(self): self.cursor_value = Cursor()
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def cursor(self): return self.cursor_value

        connection = Connection()
        connect.return_value = connection
        response = self.client.delete(
            f"/api/v1/customer/mail/domains/{domain_id}", headers=self.customer_headers
        )
        self.assertEqual(response.status_code, 202)
        self.assertTrue(response.json()["resumed"])
        self.assertEqual(response.json()["mailboxes_queued"], 2)
        self.assertEqual(response.json()["aliases_queued"], 1)
        queued = [(call.args[2], call.args[3]) for call in enqueue.call_args_list]
        self.assertEqual([item[0] for item in queued], [
            "mailbox_delete", "mailbox_delete", "alias_create", "alias_delete", "domain_delete"
        ])
        self.assertEqual([item[1] for item in queued[:2]], [deleting_mailbox, pending_mailbox])
        self.assertEqual(queued[2][1], alias_id)
        self.assertEqual(queued[3][1], alias_id)
        self.assertTrue(all(call.kwargs.get("retry_dead") for call in enqueue.call_args_list))
        self.assertTrue(all(call.kwargs.get("retry_dead") for call in enqueue.call_args_list))
        self.assertEqual(audit.call_count, 0)
        sql = "\\n".join(query for query, _ in connection.cursor_value.calls)
        self.assertIn("status <> 'deleted'", sql)

    @patch("app.mail_admin.connect")
    def test_mail_domain_list_is_read_only_and_does_not_enroll_hosting_domains(self, connect):
        class Cursor:
            def __init__(self):
                self.queries = []
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def execute(self, query, params):
                self.queries.append(query)
            def fetchall(self): return []
        class Connection:
            def __init__(self): self.cursor_value = Cursor()
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def cursor(self): return self.cursor_value

        connection = Connection()
        connect.return_value = connection
        response = self.client.get(
            "/api/v1/customer/mail/domains",
            headers=self.customer_headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])
        self.assertEqual(len(connection.cursor_value.queries), 1)
        query = connection.cursor_value.queries[0].upper()
        self.assertIn("SELECT", query)
        self.assertIn("Picho_MAIL_DOMAINS".upper(), query)
        self.assertTrue(query.lstrip().startswith("SELECT"))
        self.assertNotIn("INSERT INTO", query)
        self.assertNotIn("UPDATE Picho_MAIL_DOMAINS", query)
        self.assertNotIn("Picho_DOMAIN_CONNECTIONS", query)

if __name__ == "__main__":
    unittest.main()
