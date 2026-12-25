"""PH-12 customer account-state lifecycle integration tests."""
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from fastapi.testclient import TestClient

from app.auth import issue_access_token
from app.main import app
from app.sessions import create_session


SECRET = "picho-account-state-integration-secret-32"


@unittest.skipUnless(
    os.getenv("PICHO_RUN_DB_INTEGRATION") == "1",
    "requires dedicated PostgreSQL integration job",
)
class CustomerAccountLifecyclePostgresTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "PICHO_BOOTSTRAP_EMAIL": "account-admin@example.test",
            "PICHO_BOOTSTRAP_PASSWORD": "account-admin-password",
            "PICHO_AUTH_SECRET": SECRET,
        })
        self.env.start()
        self.client = TestClient(app)
        self.email = f"account-{uuid4().hex[:12]}@example.test"
        self.tenant_slug = f"account-{uuid4().hex[:12]}"
        self.tenant_id = None
        self.customer_id = None
        operator_identity = {"sub": "account-admin@example.test", "role": "operator"}
        operator_session = create_session(operator_identity, 3600)
        self.operator_token = issue_access_token(
            operator_identity["sub"], operator_identity["role"], SECRET,
            session_id=operator_session,
        )

    def _db(self):
        return psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
            row_factory=dict_row,
        )

    def _register_and_verify(self):
        with patch("app.main.send_verification_email") as send_email:
            registration = self.client.post("/api/v1/customers/register", json={
                "email": self.email,
                "password": "a-strong-account-test-password",
                "workspace_name": "Account State Workspace",
                "workspace_slug": self.tenant_slug,
            })
        self.assertEqual(registration.status_code, 202, registration.text)
        verification_token = send_email.call_args.args[1]
        with self._db() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT id FROM picho_customers WHERE email=%s", (self.email,))
                self.customer_id = str(cursor.fetchone()["id"])
        self.tenant_id = registration.json()["customer"]["tenant_id"]
        verified = self.client.post(
            "/api/v1/customers/verify-email", data={"token": verification_token}
        )
        self.assertEqual(verified.status_code, 200, verified.text)

    def tearDown(self):
        self.client.close()
        if self.customer_id:
            with self._db() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "DELETE FROM picho_auth_sessions WHERE subject IN (%s,%s)",
                        (self.email, "account-admin@example.test"),
                    )
                    cursor.execute("DELETE FROM picho_tenants WHERE id=%s", (self.tenant_id,))
                    cursor.execute("DELETE FROM picho_customers WHERE id=%s", (self.customer_id,))
        else:
            with self._db() as connection:
                connection.execute(
                    "DELETE FROM picho_auth_sessions WHERE subject=%s",
                    ("account-admin@example.test",),
                )
        self.env.stop()

    def test_suspend_revokes_existing_sessions_and_blocks_new_login(self):
        self._register_and_verify()
        login = self.client.post("/api/v1/customers/token", json={
            "email": self.email, "password": "a-strong-account-test-password",
        })
        self.assertEqual(login.status_code, 200, login.text)
        customer_headers = {"Authorization": "Bearer " + login.json()["access_token"]}
        before = self.client.get("/api/v1/customer/workspace", headers=customer_headers)
        self.assertEqual(before.status_code, 200, before.text)

        suspended = self.client.patch(
            f"/api/v1/admin/customers/{self.customer_id}/status",
            headers={"Authorization": "Bearer " + self.operator_token},
            json={"status": "suspended", "reason": "Security investigation"},
        )
        self.assertEqual(suspended.status_code, 200, suspended.text)
        self.assertEqual(suspended.json()["revoked_sessions"], 1)

        after = self.client.get("/api/v1/customer/workspace", headers=customer_headers)
        self.assertEqual(after.status_code, 401, after.text)
        self.assertEqual(after.json()["detail"], "session_invalid_or_revoked")

        blocked_login = self.client.post("/api/v1/customers/token", json={
            "email": self.email, "password": "a-strong-account-test-password",
        })
        self.assertEqual(blocked_login.status_code, 403, blocked_login.text)
        self.assertEqual(blocked_login.json()["detail"], "customer_account_inactive")

        with self._db() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT previous_status,new_status,actor,reason FROM picho_customer_account_audit WHERE customer_id=%s",
                    (self.customer_id,),
                )
                audit = cursor.fetchone()
                self.assertEqual(audit["previous_status"], "active")
                self.assertEqual(audit["new_status"], "suspended")
                self.assertEqual(audit["actor"], "account-admin@example.test")
                self.assertEqual(audit["reason"], "Security investigation")

        reactivated = self.client.patch(
            f"/api/v1/admin/customers/{self.customer_id}/status",
            headers={"Authorization": "Bearer " + self.operator_token},
            json={"status": "active", "reason": "Investigation cleared"},
        )
        self.assertEqual(reactivated.status_code, 200, reactivated.text)
        self.assertEqual(reactivated.json()["revoked_sessions"], 0)
        self.assertEqual(self.client.get(
            "/api/v1/customer/workspace", headers=customer_headers,
        ).status_code, 401)

        new_login = self.client.post("/api/v1/customers/token", json={
            "email": self.email, "password": "a-strong-account-test-password",
        })
        self.assertEqual(new_login.status_code, 200, new_login.text)
        new_headers = {"Authorization": "Bearer " + new_login.json()["access_token"]}
        self.assertEqual(
            self.client.get("/api/v1/customer/workspace", headers=new_headers).status_code, 200
        )

    def test_closed_account_is_terminal_and_revokes_sessions(self):
        self._register_and_verify()
        login = self.client.post("/api/v1/customers/token", json={
            "email": self.email, "password": "a-strong-account-test-password",
        })
        self.assertEqual(login.status_code, 200, login.text)
        old_headers = {"Authorization": "Bearer " + login.json()["access_token"]}

        closed = self.client.patch(
            f"/api/v1/admin/customers/{self.customer_id}/status",
            headers={"Authorization": "Bearer " + self.operator_token},
            json={"status": "closed", "reason": "Customer closure requested"},
        )
        self.assertEqual(closed.status_code, 200, closed.text)
        self.assertEqual(closed.json()["account_status"], "closed")
        self.assertEqual(closed.json()["revoked_sessions"], 1)
        self.assertEqual(
            self.client.get("/api/v1/customer/workspace", headers=old_headers).status_code, 401
        )

        reopen = self.client.patch(
            f"/api/v1/admin/customers/{self.customer_id}/status",
            headers={"Authorization": "Bearer " + self.operator_token},
            json={"status": "active", "reason": "Attempted reopen"},
        )
        self.assertEqual(reopen.status_code, 409, reopen.text)
        login_after_close = self.client.post("/api/v1/customers/token", json={
            "email": self.email, "password": "a-strong-account-test-password",
        })
        self.assertEqual(login_after_close.status_code, 403, login_after_close.text)
