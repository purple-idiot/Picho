"""PH-12 MFA lifecycle PostgreSQL integration tests."""
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from fastapi.testclient import TestClient

from app.main import app
from app.mfa import totp_code


SECRET = "picho-mfa-integration-auth-secret-32-bytes"
ENCRYPTION_SECRET = "picho-mfa-integration-encryption-secret-32-bytes"


@unittest.skipUnless(os.getenv("PICHO_RUN_DB_INTEGRATION") == "1",
                     "requires dedicated PostgreSQL integration job")
class MfaLifecyclePostgresTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "PICHO_BOOTSTRAP_EMAIL":"operator@example.test",
            "PICHO_BOOTSTRAP_PASSWORD":"test-only-bootstrap-password",
            "PICHO_AUTH_SECRET": SECRET,
            "PICHO_MFA_ENCRYPTION_SECRET": ENCRYPTION_SECRET,
        })
        self.env.start()
        self.client = TestClient(app)
        self.email = f"mfa-{uuid4().hex[:12]}@example.test"
        self.slug = f"mfa-{uuid4().hex[:12]}"
        self.customer_id = None
        self.tenant_id = None

    def _db(self):
        return psycopg.connect(
            host=os.getenv("PGHOST","127.0.0.1"), port=int(os.getenv("PGPORT","5432")),
            dbname=os.getenv("PGDATABASE","picho"), user=os.getenv("PGUSER","picho"),
            password=os.getenv("PGPASSWORD",""), row_factory=dict_row,
        )

    def _register_and_login(self):
        operator_login = self.client.post("/api/v1/auth/login", json={
            "email":"operator@example.test",
            "password":"test-only-bootstrap-password",
        })
        self.assertEqual(operator_login.status_code,200,operator_login.text)
        registration = self.client.post("/api/v1/admin/customers", json={
            "email":self.email, "password":"mfa-customer-password-2026",
            "workspace_name":"MFA Integration Workspace", "workspace_slug":self.slug,
            "hosting_plan_slug":"picho-test-shared",
        }, headers={"Authorization":"Bearer "+operator_login.json()["access_token"]})
        self.assertEqual(registration.status_code,201,registration.text)
        self.tenant_id = registration.json()["customer"]["tenant_id"]
        with self._db() as db:
            with db.cursor() as cursor:
                cursor.execute("SELECT id FROM picho_customers WHERE email=%s",(self.email,))
                self.customer_id = str(cursor.fetchone()["id"])
        login = self.client.post("/api/v1/customers/token",json={
            "email":self.email,"password":"mfa-customer-password-2026"})
        self.assertEqual(login.status_code,200,login.text)
        self.assertIn("access_token",login.json())
        return {"Authorization":"Bearer "+login.json()["access_token"]}

    def tearDown(self):
        self.client.close()
        with self._db() as db:
            with db.cursor() as cursor:
                cursor.execute("DELETE FROM picho_auth_sessions WHERE subject IN (%s,%s)",
                               (self.email,"operator@example.test"))
                cursor.execute("DELETE FROM picho_auth_mfa_challenges WHERE subject IN (%s,%s)",
                               (self.email,"operator@example.test"))
                cursor.execute("DELETE FROM picho_auth_mfa WHERE subject IN (%s,%s)",
                               (self.email,"operator@example.test"))
                cursor.execute("DELETE FROM picho_auth_mfa_audit WHERE subject IN (%s,%s)",
                               (self.email,"operator@example.test"))
                if self.tenant_id:
                    cursor.execute("DELETE FROM picho_tenants WHERE id=%s",(self.tenant_id,))
                if self.customer_id:
                    cursor.execute("DELETE FROM picho_customers WHERE id=%s",(self.customer_id,))
        self.env.stop()

    def test_bootstrap_operator_can_enable_mfa_and_must_complete_challenge(self):
        login = self.client.post("/api/v1/auth/token",json={
            "email":"operator@example.test","password":"test-only-bootstrap-password"})
        self.assertEqual(login.status_code,200,login.text)
        self.assertIn("access_token",login.json())
        headers={"Authorization":"Bearer "+login.json()["access_token"]}
        started=self.client.post("/api/v1/auth/mfa/enroll",headers=headers,json={
            "current_password":"test-only-bootstrap-password"})
        self.assertEqual(started.status_code,200,started.text)
        secret=started.json()["secret"]
        confirmed=self.client.post("/api/v1/auth/mfa/confirm",headers=headers,json={
            "code":totp_code(secret)})
        self.assertEqual(confirmed.status_code,200,confirmed.text)
        self.assertEqual(len(confirmed.json()["recovery_codes"]),10)
        revoked=self.client.get("/api/v1/auth/me",headers=headers)
        self.assertEqual(revoked.status_code,401,revoked.text)

        second_login=self.client.post("/api/v1/auth/token",json={
            "email":"operator@example.test","password":"test-only-bootstrap-password"})
        self.assertEqual(second_login.status_code,200,second_login.text)
        self.assertTrue(second_login.json()["mfa_required"])
        with self._db() as db:
            with db.cursor() as cursor:
                cursor.execute("SELECT last_totp_step FROM picho_auth_mfa WHERE subject=%s",
                               ("operator@example.test",))
                last_step=cursor.fetchone()["last_totp_step"]
        completed=self.client.post("/api/v1/auth/mfa/challenge",json={
            "challenge_token":second_login.json()["challenge_token"],
            "code":totp_code(secret,at=(last_step+1)*30),
        })
        self.assertEqual(completed.status_code,200,completed.text)
        identity=self.client.get("/api/v1/auth/me",headers={
            "Authorization":"Bearer "+completed.json()["access_token"]})
        self.assertEqual(identity.status_code,200,identity.text)
        self.assertEqual(identity.json()["role"],"operator")

    def test_totp_enrollment_login_recovery_and_disable_lifecycle(self):
        initial_headers = self._register_and_login()
        status = self.client.get("/api/v1/auth/mfa/status",headers=initial_headers)
        self.assertEqual(status.status_code,200,status.text)
        self.assertFalse(status.json()["enabled"])

        enrollment = self.client.post("/api/v1/auth/mfa/enroll",headers=initial_headers,json={
            "current_password":"mfa-customer-password-2026"})
        self.assertEqual(enrollment.status_code,200,enrollment.text)
        secret = enrollment.json()["secret"]
        self.assertIn("otpauth://totp/",enrollment.json()["provisioning_uri"])
        with self._db() as db:
            with db.cursor() as cursor:
                cursor.execute("SELECT pending_secret_encrypted,enabled_at FROM picho_auth_mfa WHERE subject=%s",
                               (self.email,))
                row=cursor.fetchone()
                self.assertNotIn(secret,row["pending_secret_encrypted"])
                self.assertIsNone(row["enabled_at"])

        confirm_code = totp_code(secret)
        confirmed = self.client.post("/api/v1/auth/mfa/confirm",headers=initial_headers,
                                     json={"code":confirm_code})
        self.assertEqual(confirmed.status_code,200,confirmed.text)
        recovery_codes = confirmed.json()["recovery_codes"]
        self.assertEqual(len(recovery_codes),10)
        self.assertTrue(all("-" in code for code in recovery_codes))

        old_session = self.client.get("/api/v1/customer/sites",headers=initial_headers)
        self.assertEqual(old_session.status_code,401,old_session.text)

        login = self.client.post("/api/v1/customers/token",json={
            "email":self.email,"password":"mfa-customer-password-2026"})
        self.assertEqual(login.status_code,200,login.text)
        self.assertTrue(login.json()["mfa_required"])
        self.assertNotIn("access_token",login.json())
        challenge_token = login.json()["challenge_token"]

        with self._db() as db:
            with db.cursor() as cursor:
                cursor.execute("SELECT last_totp_step FROM picho_auth_mfa WHERE subject=%s",(self.email,))
                used_step=cursor.fetchone()["last_totp_step"]
        replay = self.client.post("/api/v1/auth/mfa/challenge",json={
            "challenge_token":challenge_token,"code":totp_code(secret,at=used_step*30)})
        self.assertEqual(replay.status_code,401,replay.text)

        next_step = used_step + 1
        valid_totp = self.client.post("/api/v1/auth/mfa/challenge",json={
            "challenge_token":challenge_token,"code":totp_code(secret,at=next_step*30)})
        self.assertEqual(valid_totp.status_code,200,valid_totp.text)
        replayed_challenge = self.client.post("/api/v1/auth/mfa/challenge",json={
            "challenge_token":challenge_token,"code":totp_code(secret,at=(next_step+1)*30)})
        self.assertEqual(replayed_challenge.status_code,401,replayed_challenge.text)
        totp_headers={"Authorization":"Bearer "+valid_totp.json()["access_token"]}
        self.assertEqual(self.client.get("/api/v1/customer/sites",headers=totp_headers).status_code,200)

        recovery_login = self.client.post("/api/v1/customers/token",json={
            "email":self.email,"password":"mfa-customer-password-2026"})
        self.assertTrue(recovery_login.json()["mfa_required"])
        recovery_auth = self.client.post("/api/v1/auth/mfa/challenge",json={
            "challenge_token":recovery_login.json()["challenge_token"],"code":recovery_codes[0]})
        self.assertEqual(recovery_auth.status_code,200,recovery_auth.text)

        reused_login = self.client.post("/api/v1/customers/token",json={
            "email":self.email,"password":"mfa-customer-password-2026"})
        reused = self.client.post("/api/v1/auth/mfa/challenge",json={
            "challenge_token":reused_login.json()["challenge_token"],"code":recovery_codes[0]})
        self.assertEqual(reused.status_code,401,reused.text)

        disable = self.client.post("/api/v1/auth/mfa/disable",
            headers={"Authorization":"Bearer "+recovery_auth.json()["access_token"]},
            json={"current_password":"mfa-customer-password-2026","code":recovery_codes[1]})
        self.assertEqual(disable.status_code,200,disable.text)
        after_disable = self.client.post("/api/v1/customers/token",json={
            "email":self.email,"password":"mfa-customer-password-2026"})
        self.assertEqual(after_disable.status_code,200,after_disable.text)
        self.assertIn("access_token",after_disable.json())
        self.assertNotIn("mfa_required",after_disable.json())

        with self._db() as db:
            with db.cursor() as cursor:
                cursor.execute("SELECT event FROM picho_auth_mfa_audit WHERE subject=%s ORDER BY created_at",
                               (self.email,))
                events=[row["event"] for row in cursor.fetchall()]
                self.assertEqual(events.count("enabled"),1)
                self.assertEqual(events.count("disabled"),1)
                self.assertGreaterEqual(events.count("recovery_code_used"),2)
                cursor.execute("SELECT count(*) AS n FROM picho_auth_mfa WHERE subject=%s",(self.email,))
                self.assertEqual(cursor.fetchone()["n"],0)


if __name__ == "__main__":
    unittest.main()
