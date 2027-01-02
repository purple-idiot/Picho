"""PostgreSQL integration coverage for Picho Mail mailbox records."""
import os
import unittest
from uuid import uuid4
from fastapi.testclient import TestClient
from app.auth import issue_access_token
from app.sessions import create_session
from app.mail_admin import connect
from app.mail_operations import sync_alerts
from app.main import app

@unittest.skipUnless(os.getenv("PICHO_RUN_DB_INTEGRATION") == "1",
                     "PostgreSQL integration is enabled in the Picho CI job")
class MailboxDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.tenant = uuid4()
        self.slug = "mail-" + self.tenant.hex[:12]
        self.customer = uuid4()
        with connect() as db:
            with db.cursor() as c:
                c.execute("INSERT INTO picho_tenants(id,name,slug) VALUES(%s,%s,%s)",
                          (self.tenant,"Mail integration workspace",self.slug))
                c.execute(
                    """INSERT INTO picho_customers
                       (id,email,password_hash,email_verified_at)
                       VALUES (%s,%s,%s,NOW())""",
                    (self.customer, "mail-owner@example.test", "integration-only-not-a-password-hash"),
                )
                c.execute(
                    "INSERT INTO picho_tenant_memberships(tenant_id,customer_id,role) VALUES(%s,%s,'owner')",
                    (self.tenant, self.customer),
                )
        secret = os.getenv("PICHO_AUTH_SECRET","test-only-secret-with-at-least-32-bytes")
        identity = {"sub": "mail-owner@example.test", "role": "customer", "tenant_id": str(self.tenant)}
        session_id = create_session(identity, 3600)
        token = issue_access_token("mail-owner@example.test","customer",secret,tenant_id=str(self.tenant),session_id=session_id)
        self.client = TestClient(app)
        self.headers = {"Authorization":"Bearer "+token}

    def operator_headers(self):
        secret = os.getenv("PICHO_AUTH_SECRET","test-only-secret-with-at-least-32-bytes")
        identity = {"sub": "operator@example.test", "role": "operator"}
        session_id = create_session(identity, 3600)
        token = issue_access_token(
            identity["sub"], identity["role"], secret, session_id=session_id
        )
        return {"Authorization": "Bearer " + token}

    def tearDown(self):
        self.client.close()
        with connect() as db:
            with db.cursor() as c:
                c.execute(
                    "DELETE FROM picho_auth_sessions WHERE (subject=%s AND tenant_id=%s) OR (subject=%s AND role='operator')",
                    ("mail-owner@example.test", self.tenant, "operator@example.test"),
                )
                c.execute("DELETE FROM picho_tenants WHERE id=%s",(self.tenant,))
                c.execute("DELETE FROM picho_customers WHERE id=%s",(self.customer,))

    def test_active_verified_domain_connection_can_be_registered_for_mail(self):
        hostname = "connected-" + self.tenant.hex[:8] + ".test"
        connection_id = uuid4()
        with connect() as db:
            with db.cursor() as c:
                c.execute(
                    """INSERT INTO picho_domain_connections
                       (id,tenant_id,hostname,connection_type,status)
                       VALUES(%s,%s,%s,'ns','active')""",
                    (connection_id, self.tenant, hostname),
                )
        response = self.client.post(
            "/api/v1/customer/mail/domains",
            headers=self.headers,
            json={"domain_name": hostname},
        )
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["status"], "verified")
        with connect() as db:
            with db.cursor() as c:
                c.execute(
                    "SELECT status FROM picho_mail_domains WHERE id=%s AND tenant_id=%s",
                    (response.json()["id"], self.tenant),
                )
                self.assertEqual(c.fetchone()["status"], "verified")

    def test_active_hosting_connection_is_not_implicitly_enrolled_in_mail_inventory(self):
        hostname = "web-only-" + self.tenant.hex[:8] + ".test"
        connection_id = uuid4()
        with connect() as db:
            with db.cursor() as c:
                c.execute(
                    """INSERT INTO picho_domain_connections
                       (id,tenant_id,hostname,connection_type,status)
                       VALUES(%s,%s,%s,'ns','active')""",
                    (connection_id, self.tenant, hostname),
                )

        first = self.client.get("/api/v1/customer/mail/domains", headers=self.headers)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertFalse(any(row["domain_name"] == hostname for row in first.json()))

        second = self.client.get("/api/v1/customer/mail/domains", headers=self.headers)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertFalse(any(row["domain_name"] == hostname for row in second.json()))

        # Mail listing must not delete, mutate, or implicitly enroll the separate hosting resource.
        with connect() as db:
            with db.cursor() as c:
                c.execute(
                    "SELECT status FROM picho_domain_connections WHERE id=%s AND tenant_id=%s",
                    (connection_id, self.tenant),
                )
                self.assertEqual(c.fetchone()["status"], "active")
                c.execute(
                    "SELECT count(*) AS n FROM picho_mail_domains WHERE tenant_id=%s AND domain_name=%s",
                    (self.tenant, hostname),
                )
                self.assertEqual(c.fetchone()["n"], 0)

    def test_domain_mailbox_alias_lifecycle_and_tenant_isolation(self):
        hostname = "example-" + self.tenant.hex[:8] + ".test"
        connection_id = uuid4()
        with connect() as db:
            with db.cursor() as c:
                c.execute(
                    """INSERT INTO picho_domain_connections
                       (id,tenant_id,hostname,connection_type,status)
                       VALUES(%s,%s,%s,'ns','active')""",
                    (connection_id, self.tenant, hostname),
                )
        domain = self.client.post("/api/v1/customer/mail/domains",headers=self.headers,
            json={"domain_name":hostname})
        self.assertEqual(domain.status_code,201,domain.text)
        domain_id = domain.json()["id"]
        # Ownership and mail DNS readiness are separate from Brevo activation.
        with connect() as db:
            with db.cursor() as c:
                c.execute("UPDATE picho_mail_domains SET status='verified',dns_status='verified' WHERE id=%s",(domain_id,))
        mailbox_url = f"/api/v1/customer/mail/domains/{domain_id}/mailboxes"
        mailbox_payload = {"local_part":"info","password":"correct-horse-battery-staple","quota_bytes":10485760}
        # A verified ownership/DNS state alone must not bypass Brevo registration.
        blocked = self.client.post(mailbox_url, headers=self.headers, json=mailbox_payload)
        self.assertEqual(blocked.status_code,409,blocked.text)
        self.assertEqual(blocked.json()["detail"],"mail_domain_brevo_not_registered")
        sender_domain_id = uuid4()
        with connect() as db:
            with db.cursor() as c:
                c.execute(
                    """INSERT INTO picho_brevo_sender_domains
                       (id,tenant_id,mail_domain_id,domain_connection_id,provider_domain_name,
                        registration_status,dns_publication_status,created_by,updated_by)
                       VALUES(%s,%s,%s,%s,%s,'registered','conflict','integration-test','integration-test')""",
                    (sender_domain_id, self.tenant, domain_id, connection_id, hostname),
                )
        # Registration without successful Brevo DNS publication is still ineligible.
        blocked = self.client.post(mailbox_url, headers=self.headers, json=mailbox_payload)
        self.assertEqual(blocked.status_code,409,blocked.text)
        self.assertEqual(blocked.json()["detail"],"mail_domain_brevo_dns_not_published")
        with connect() as db:
            with db.cursor() as c:
                c.execute(
                    """UPDATE picho_brevo_sender_domains
                       SET dns_publication_status='prepared',verified=TRUE,authenticated=TRUE
                       WHERE id=%s AND tenant_id=%s""",
                    (sender_domain_id, self.tenant),
                )
        # The customer-facing mailbox form accepts an eight-character password.
        mailbox_payload["password"] = "mailpass"
        created = self.client.post(mailbox_url, headers=self.headers, json=mailbox_payload)
        self.assertEqual(created.status_code,201,created.text)
        mailbox = created.json()
        self.assertEqual(mailbox["status"],"provisioning")
        with connect() as db:
            with db.cursor() as c:
                c.execute("SELECT action,status,payload FROM picho_mail_provisioning_jobs WHERE resource_id=%s",(mailbox["id"],))
                job=c.fetchone()
                self.assertEqual(job["action"],"mailbox_create")
                self.assertEqual(job["status"],"pending")
                self.assertEqual(job["payload"]["email"],"info@example-"+self.tenant.hex[:8]+".test")
                self.assertTrue(job["payload"]["password_hash"].startswith("$6$"))
        self.assertNotIn("password_hash",mailbox)
        self.assertEqual(mailbox["local_part"],"info")
        with connect() as db:
            with db.cursor() as c:
                c.execute("SELECT password_hash FROM picho_mailboxes WHERE id=%s",(mailbox["id"],))
                stored = c.fetchone()["password_hash"]
                self.assertNotEqual(stored,"correct-horse-battery-staple")
                self.assertTrue(stored.startswith("$6$"))
        listed = self.client.get("/api/v1/customer/mail/mailboxes",headers=self.headers)
        self.assertEqual(listed.status_code,200)
        self.assertEqual([x["id"] for x in listed.json()],[mailbox["id"]])
        alias = self.client.post(f"/api/v1/customer/mail/domains/{domain_id}/aliases",
            headers=self.headers,json={"local_part":"sales","destination":"info@example.test"})
        self.assertEqual(alias.status_code,201,alias.text)
        self.assertEqual(self.client.get("/api/v1/customer/mail/aliases",headers=self.headers).json()[0]["local_part"],"sales")
        other = uuid4()
        other_customer = uuid4()
        other_slug = "other-mail-" + other.hex[:12]
        with connect() as db:
            with db.cursor() as c:
                c.execute(
                    "INSERT INTO picho_tenants(id,name,slug) VALUES(%s,%s,%s)",
                    (other, "Other mail workspace", other_slug),
                )
                c.execute(
                    """INSERT INTO picho_customers
                       (id,email,password_hash,email_verified_at)
                       VALUES (%s,%s,%s,NOW())""",
                    (other_customer, "other-mail@example.test", "integration-only-not-a-password-hash"),
                )
                c.execute(
                    "INSERT INTO picho_tenant_memberships(tenant_id,customer_id,role) VALUES(%s,%s,'owner')",
                    (other, other_customer),
                )
        other_identity = {
            "sub": "other-mail@example.test", "role": "customer", "tenant_id": str(other)
        }
        other_session_id = create_session(other_identity, 3600)
        other_token = issue_access_token(
            "other-mail@example.test", "customer",
            os.getenv("PICHO_AUTH_SECRET","test-only-secret-with-at-least-32-bytes"),
            tenant_id=str(other), session_id=other_session_id,
        )
        try:
            hidden = self.client.get("/api/v1/customer/mail/mailboxes",
                headers={"Authorization":"Bearer "+other_token})
            self.assertEqual(hidden.status_code,200)
            self.assertEqual(hidden.json(),[])
        finally:
            with connect() as db:
                with db.cursor() as c:
                    c.execute("DELETE FROM picho_auth_sessions WHERE tenant_id=%s", (other,))
                    c.execute("DELETE FROM picho_tenants WHERE id=%s", (other,))
                    c.execute("DELETE FROM picho_customers WHERE id=%s", (other_customer,))


    def test_operator_domain_lifecycle_and_dead_job_retry_are_audited(self):
        domain = self.client.post("/api/v1/customer/mail/domains",headers=self.headers,
            json={"domain_name":"ops-"+self.tenant.hex[:8]+".test"})
        self.assertEqual(domain.status_code,201,domain.text)
        domain_id = domain.json()["id"]
        with connect() as db:
            with db.cursor() as c:
                c.execute("UPDATE picho_mail_domains SET status='verified',dns_status='verified' WHERE id=%s",(domain_id,))

        operator_headers = self.operator_headers()

        suspended = self.client.post(f"/api/v1/admin/mail/domains/{domain_id}/suspend",headers=operator_headers)
        self.assertEqual(suspended.status_code,200,suspended.text)
        self.assertEqual(suspended.json()["status"],"suspended")
        reactivated = self.client.post(f"/api/v1/admin/mail/domains/{domain_id}/reactivate",headers=operator_headers)
        self.assertEqual(reactivated.status_code,200,reactivated.text)
        self.assertEqual(reactivated.json()["status"],"verified")

        job_id = uuid4()
        resource_id = uuid4()
        with connect() as db:
            with db.cursor() as c:
                c.execute("""INSERT INTO picho_mail_provisioning_jobs
                    (id,tenant_id,action,resource_id,idempotency_key,payload,status,attempts)
                    VALUES(%s,%s,'mailbox_suspend',%s,%s,'{}'::jsonb,'dead',12)""",
                    (job_id,self.tenant,resource_id,"test-retry-"+job_id.hex))
        retried = self.client.post(f"/api/v1/admin/mail/provisioning-jobs/{job_id}/retry",headers=operator_headers)
        self.assertEqual(retried.status_code,200,retried.text)
        self.assertEqual(retried.json()["status"],"pending")
        with connect() as db:
            with db.cursor() as c:
                c.execute("SELECT action FROM picho_mail_audit_events WHERE resource_id=%s ORDER BY occurred_at",(domain_id,))
                actions=[row["action"] for row in c.fetchall()]
                self.assertIn("domain_suspended",actions)
                self.assertIn("domain_reactivated",actions)
                c.execute("SELECT action FROM picho_mail_audit_events WHERE resource_id=%s",(resource_id,))
                retry_actions=[row["action"] for row in c.fetchall()]
                self.assertIn("mail_provisioning_retried",retry_actions)


    def test_operator_complaint_triage_and_operations_alert_lifecycle(self):
        domain = self.client.post("/api/v1/customer/mail/domains",headers=self.headers,
            json={"domain_name":"abuse-"+self.tenant.hex[:8]+".test"})
        self.assertEqual(domain.status_code,201,domain.text)
        domain_id = domain.json()["id"]
        operator_headers = self.operator_headers()

        customer_forbidden = self.client.get(
            "/api/v1/admin/mail/complaints", headers=self.headers
        )
        self.assertEqual(customer_forbidden.status_code, 403)

        report = self.client.post("/api/v1/admin/mail/complaints",headers=operator_headers,
            json={"domain_id":domain_id,"source":"provider_feedback_loop","category":"spam",
                  "provider_reference":"feedback-"+self.tenant.hex,
                  "recipient_address":"abuse@abuse-"+self.tenant.hex[:8]+".test",
                  "summary":"Provider feedback loop reported repeated spam complaints."})
        self.assertEqual(report.status_code,201,report.text)
        self.assertEqual(report.json()["status"],"new")
        duplicate = self.client.post("/api/v1/admin/mail/complaints",headers=operator_headers,
            json={"domain_id":domain_id,"source":"provider_feedback_loop","category":"spam",
                  "provider_reference":"feedback-"+self.tenant.hex,
                  "recipient_address":"abuse@abuse-"+self.tenant.hex[:8]+".test",
                  "summary":"Duplicate provider reference must be rejected."})
        self.assertEqual(duplicate.status_code,409)
        listed = self.client.get("/api/v1/admin/mail/complaints?status=new",headers=operator_headers)
        self.assertEqual(listed.status_code,200,listed.text)
        self.assertTrue(any(row["id"]==report.json()["id"] for row in listed.json()))
        updated = self.client.patch(f"/api/v1/admin/mail/complaints/{report.json()['id']}",
            headers=operator_headers,json={"status":"actioned","resolution_note":"Mailbox suspended after operator review."})
        self.assertEqual(updated.status_code,200,updated.text)
        self.assertEqual(updated.json()["status"],"actioned")

        condition={"alert_key":"mail-provisioning:dead-letter","severity":"critical",
                   "title":"Picho Mail provisioning dead-letter jobs",
                   "details":"1 provisioning job requires operator investigation."}
        sync_alerts([condition])
        alerts = self.client.get("/api/v1/admin/mail/operations/alerts?status=open",headers=operator_headers)
        self.assertEqual(alerts.status_code,200,alerts.text)
        alert = next(row for row in alerts.json() if row["alert_key"]==condition["alert_key"])
        ack = self.client.post(f"/api/v1/admin/mail/operations/alerts/{alert['id']}/acknowledge",
            headers=operator_headers)
        self.assertEqual(ack.status_code,200,ack.text)
        self.assertEqual(ack.json()["status"],"acknowledged")
        sync_alerts([])
        resolved = self.client.get("/api/v1/admin/mail/operations/alerts?status=resolved",headers=operator_headers)
        self.assertTrue(any(row["id"]==alert["id"] for row in resolved.json()))
        sync_alerts([condition])
        reopened = self.client.get("/api/v1/admin/mail/operations/alerts?status=open",headers=operator_headers)
        self.assertTrue(any(row["id"]==alert["id"] for row in reopened.json()))
        with connect() as db:
            with db.cursor() as c:
                c.execute("UPDATE picho_mail_ops_alerts SET notification_status='dead' WHERE id=%s",(alert["id"],))
        retried = self.client.post(f"/api/v1/admin/mail/operations/alerts/{alert['id']}/retry-notification",
            headers=operator_headers)
        self.assertEqual(retried.status_code,200,retried.text)
        self.assertEqual(retried.json()["notification_status"],"pending")

if __name__ == "__main__":
    unittest.main()
