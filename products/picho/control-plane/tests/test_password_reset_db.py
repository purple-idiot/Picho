"""PH-12 customer password reset PostgreSQL integration tests."""
import hashlib
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from fastapi.testclient import TestClient

from app.customers import verify_password
from app.main import app


@unittest.skipUnless(os.getenv("PICHO_RUN_DB_INTEGRATION") == "1",
                     "requires dedicated PostgreSQL integration job")
class CustomerPasswordResetPostgresTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "PICHO_AUTH_SECRET":"picho-password-reset-integration-secret-32",
            "PICHO_BOOTSTRAP_EMAIL":"password-reset-operator@example.test",
            "PICHO_BOOTSTRAP_PASSWORD":"password-reset-operator-test-password",
        })
        self.env.start()
        self.client = TestClient(app)
        self.email = f"password-{uuid4().hex[:12]}@example.test"
        self.slug = f"password-{uuid4().hex[:12]}"
        self.customer_id = None
        self.tenant_id = None

    def _db(self):
        return psycopg.connect(
            host=os.getenv("PGHOST","127.0.0.1"), port=int(os.getenv("PGPORT","5432")),
            dbname=os.getenv("PGDATABASE","picho"), user=os.getenv("PGUSER","picho"),
            password=os.getenv("PGPASSWORD",""), row_factory=dict_row,
        )

    def _register_verify_login(self):
        operator_login = self.client.post("/api/v1/auth/login", json={
            "email":"password-reset-operator@example.test",
            "password":"password-reset-operator-test-password",
        })
        self.assertEqual(operator_login.status_code,200,operator_login.text)
        registration = self.client.post("/api/v1/admin/customers", json={
            "email":self.email,"password":"original-customer-password-2026",
            "workspace_name":"Password Reset Workspace","workspace_slug":self.slug,
            "hosting_plan_slug":"picho-test-shared",
        }, headers={"Authorization":"Bearer "+operator_login.json()["access_token"]})
        self.assertEqual(registration.status_code,201,registration.text)
        self.tenant_id = registration.json()["customer"]["tenant_id"]
        with self._db() as db:
            with db.cursor() as cursor:
                cursor.execute("SELECT id FROM picho_customers WHERE email=%s",(self.email,))
                self.customer_id = str(cursor.fetchone()["id"])
        login = self.client.post("/api/v1/customers/token",json={
            "email":self.email,"password":"original-customer-password-2026"})
        self.assertEqual(login.status_code,200,login.text)
        return {"Authorization":"Bearer "+login.json()["access_token"]}

    def tearDown(self):
        self.client.close()
        with self._db() as db:
            with db.cursor() as cursor:
                cursor.execute("DELETE FROM picho_auth_sessions WHERE subject=%s",(self.email,))
                if self.tenant_id:
                    cursor.execute("DELETE FROM picho_tenants WHERE id=%s",(self.tenant_id,))
                if self.customer_id:
                    cursor.execute("DELETE FROM picho_customers WHERE id=%s",(self.customer_id,))
        self.env.stop()

    def test_reset_changes_password_consumes_token_and_revokes_sessions(self):
        old_headers = self._register_verify_login()
        with self._db() as db:
            with db.cursor() as cursor:
                cursor.execute("SELECT count(*) AS n FROM picho_auth_sessions WHERE subject=%s AND revoked_at IS NULL",
                               (self.email,))
                self.assertEqual(cursor.fetchone()["n"],1)
        with patch("app.main.send_password_reset_email") as send_email:
            requested = self.client.post("/api/v1/customers/password-reset/request",
                                         json={"email":self.email})
        self.assertEqual(requested.status_code,202,requested.text)
        raw = send_email.call_args.args[1]
        token_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        with self._db() as db:
            with db.cursor() as cursor:
                cursor.execute("SELECT token_hash,consumed_at FROM picho_customer_password_reset_tokens WHERE customer_id=%s",
                               (self.customer_id,))
                stored = cursor.fetchone()
                self.assertEqual(stored["token_hash"].strip(),token_hash)
                self.assertNotEqual(stored["token_hash"].strip(),raw)
                self.assertIsNone(stored["consumed_at"])
        new_password = "brand-new-customer-password-2026"
        completed = self.client.post("/api/v1/customers/password-reset/complete",
                                     json={"token":raw,"password":new_password})
        self.assertEqual(completed.status_code,200,completed.text)
        stale = self.client.get("/api/v1/customer/sites",headers=old_headers)
        self.assertEqual(stale.status_code,401,stale.text)
        reused = self.client.post("/api/v1/customers/password-reset/complete",
                                  json={"token":raw,"password":"another-new-password-2026"})
        self.assertEqual(reused.status_code,400,reused.text)
        with self._db() as db:
            with db.cursor() as cursor:
                cursor.execute("SELECT password_hash FROM picho_customers WHERE id=%s",(self.customer_id,))
                self.assertTrue(verify_password(new_password,cursor.fetchone()["password_hash"]))
                cursor.execute("SELECT revoked_at,revoke_reason FROM picho_auth_sessions WHERE subject=%s",
                               (self.email,))
                rows=cursor.fetchall()
                self.assertTrue(rows)
                self.assertTrue(all(r["revoked_at"] is not None for r in rows))
                self.assertTrue(all(r["revoke_reason"]=="customer_password_reset" for r in rows))
        login = self.client.post("/api/v1/customers/token",json={"email":self.email,"password":new_password})
        self.assertEqual(login.status_code,200,login.text)

    def test_expired_reset_token_is_rejected(self):
        self._register_verify_login()
        with patch("app.main.send_password_reset_email") as send_email:
            requested = self.client.post("/api/v1/customers/password-reset/request",
                                         json={"email":self.email})
        self.assertEqual(requested.status_code,202,requested.text)
        raw = send_email.call_args.args[1]
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        with self._db() as db:
            with db.cursor() as cursor:
                cursor.execute("UPDATE picho_customer_password_reset_tokens SET expires_at=created_at+INTERVAL '1 microsecond' WHERE token_hash=%s",
                               (digest,))
        rejected = self.client.post("/api/v1/customers/password-reset/complete",
                                    json={"token":raw,"password":"brand-new-customer-password-2026"})
        self.assertEqual(rejected.status_code,400,rejected.text)
