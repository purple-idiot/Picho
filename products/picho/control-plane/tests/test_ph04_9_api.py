"""PH-04.9 deployment cancellation and retry API contract tests."""
import unittest
from uuid import uuid4

import psycopg
from unittest.mock import patch

from fastapi.testclient import TestClient
from app.main import app, current_user, cancel_deployment_record, retry_deployment_record
from app.migrate import apply_migrations, connection_settings

CUSTOMER_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
DEPLOYMENT_ID = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
USER = {
    "id": "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
    "email": "developer@example.com",
    "display_name": "Developer",
    "is_platform_admin": False,
}


class PH049DeploymentOperationsTests(unittest.TestCase):
    def setUp(self):
        app.dependency_overrides[current_user] = lambda: USER
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.clear()

    @patch("app.main.cancel_deployment_record", return_value={
        "id": DEPLOYMENT_ID, "site_id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
        "status": "cancelled",
    })
    @patch("app.main.require_writer", return_value=("developer", "Example Ltd"))
    def test_writer_can_cancel_waiting_deployment(self, _writer, cancel):
        response = self.client.post(
            f"/api/v1/customers/{CUSTOMER_ID}/deployments/{DEPLOYMENT_ID}/cancel"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "cancelled")
        cancel.assert_called_once()

    @patch("app.main.cancel_deployment_record")
    @patch("app.main.require_writer", side_effect=__import__("fastapi").HTTPException(
        status_code=403, detail="customer_developer_role_required"
    ))
    def test_viewer_cannot_cancel_deployment(self, _writer, cancel):
        response = self.client.post(
            f"/api/v1/customers/{CUSTOMER_ID}/deployments/{DEPLOYMENT_ID}/cancel"
        )
        self.assertEqual(response.status_code, 403)
        cancel.assert_not_called()

    @patch("app.main.retry_deployment_record", return_value={
        "id": "ffffffff-ffff-4fff-8fff-ffffffffffff",
        "site_id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
        "status": "validated", "publication_action": "publish",
        "rollback_target_id": None, "retry_of_deployment_id": DEPLOYMENT_ID,
        "idempotency_key": "retry-release-01", "execution_enabled": True,
    })
    @patch("app.main.require_writer", return_value=("developer", "Example Ltd"))
    def test_writer_can_retry_failed_deployment(self, _writer, retry):
        response = self.client.post(
            f"/api/v1/customers/{CUSTOMER_ID}/deployments/{DEPLOYMENT_ID}/retry",
            headers={"Idempotency-Key": "retry-release-01"},
        )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["retry_of_deployment_id"], DEPLOYMENT_ID)
        retry.assert_called_once()

    def test_platform_advertises_deployment_controls(self):
        response = self.client.get("/api/v1/platform")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["deployment_cancellation_enabled"])
        self.assertTrue(response.json()["deployment_retry_enabled"])

    @patch("app.main.psycopg.connect")
    def test_admin_overview_reports_static_deployment_execution_enabled(self, connect):
        admin = dict(USER, is_platform_admin=True)
        app.dependency_overrides[current_user] = lambda: admin
        connection = connect.return_value.__enter__.return_value
        connection.execute.return_value.fetchone.return_value = (0,)
        response = self.client.get("/api/v1/admin/overview")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["deployment_execution_enabled"], 1)

    def test_retry_requires_idempotency_key(self):
        response = self.client.post(
            f"/api/v1/customers/{CUSTOMER_ID}/deployments/{DEPLOYMENT_ID}/retry"
        )
        self.assertEqual(response.status_code, 422)



class PH049DatabaseOperationTests(unittest.TestCase):
    """Exercise cancellation/retry persistence and audit behaviour against PostgreSQL."""

    @classmethod
    def setUpClass(cls):
        apply_migrations()

    def setUp(self):
        self.customer_id = uuid4()
        self.user_id = uuid4()
        self.plan_id = uuid4()
        self.service_id = uuid4()
        self.site_id = uuid4()
        self.artifact_sha = uuid4().hex + uuid4().hex
        self.deployment_id = uuid4()
        self.settings = connection_settings()
        with psycopg.connect(**self.settings) as db:
            db.execute(
                """INSERT INTO picho.customers(id,name,slug)
                   VALUES (%s,'PH049 Test Customer',%s)""",
                (self.customer_id, "test-" + self.customer_id.hex[:12]),
            )
            db.execute(
                """INSERT INTO picho.users(id,email,password_hash,display_name)
                   VALUES (%s,%s,'unused-test-hash','PH049 Tester')""",
                (self.user_id, f"{self.user_id.hex}@example.test"),
            )
            db.execute(
                """INSERT INTO picho.hosting_plans
                   (id,slug,name,mode,cpu_millicores,memory_mb,storage_mb,bandwidth_gb)
                   VALUES (%s,%s,'PH049 Plan','shared',1000,1024,1024,100)""",
                (self.plan_id, "plan-" + self.plan_id.hex[:12]),
            )
            db.execute(
                """INSERT INTO picho.hosting_services
                   (id,customer_id,plan_id,name,status,isolation)
                   VALUES (%s,%s,%s,'PH049 Service','active','container')""",
                (self.service_id, self.customer_id, self.plan_id),
            )
            db.execute(
                """INSERT INTO picho.sites
                   (id,customer_id,hosting_service_id,name,slug,created_by)
                   VALUES (%s,%s,%s,'PH049 Site',%s,%s)""",
                (self.site_id, self.customer_id, self.service_id,
                 "site-" + self.site_id.hex[:12], self.user_id),
            )
            db.execute(
                """INSERT INTO picho.artifacts
                   (customer_id,sha256,size_bytes,storage_key,validation_status,uploaded_by,validated_at)
                   VALUES (%s,%s,12,%s,'validated',%s,now())""",
                (self.customer_id, self.artifact_sha,
                 f"{self.customer_id}/{self.artifact_sha}", self.user_id),
            )

    def tearDown(self):
        with psycopg.connect(**self.settings) as db:
            db.execute("DELETE FROM picho.deployments WHERE customer_id=%s", (self.customer_id,))
            db.execute("DELETE FROM picho.artifacts WHERE customer_id=%s", (self.customer_id,))
            db.execute("DELETE FROM picho.sites WHERE customer_id=%s", (self.customer_id,))
            db.execute("DELETE FROM picho.hosting_services WHERE customer_id=%s", (self.customer_id,))
            db.execute("DELETE FROM picho.customers WHERE id=%s", (self.customer_id,))
            db.execute("DELETE FROM picho.users WHERE id=%s", (self.user_id,))
            db.execute("DELETE FROM picho.hosting_plans WHERE id=%s", (self.plan_id,))

    def create_deployment(self, status):
        with psycopg.connect(**self.settings) as db:
            db.execute(
                """INSERT INTO picho.deployments
                   (id,customer_id,site_id,artifact_sha256,artifact_size_bytes,status,
                    idempotency_key,request_fingerprint,requested_by)
                   VALUES (%s,%s,%s,%s,12,%s,%s,%s,%s)""",
                (self.deployment_id, self.customer_id, self.site_id, self.artifact_sha,
                 status, "source-" + self.deployment_id.hex[:12], "a" * 64, self.user_id),
            )

    def test_cancel_persists_state_and_audit_event(self):
        self.create_deployment("validated")
        result = cancel_deployment_record(self.customer_id, str(self.user_id), self.deployment_id)
        self.assertEqual(result["status"], "cancelled")
        with psycopg.connect(**self.settings) as db:
            state = db.execute(
                "SELECT status::text FROM picho.deployments WHERE id=%s",
                (self.deployment_id,),
            ).fetchone()[0]
            audit = db.execute(
                """SELECT count(*) FROM picho.audit_events
                   WHERE customer_id=%s AND action='deployment.cancel' AND resource_id=%s""",
                (self.customer_id, str(self.deployment_id)),
            ).fetchone()[0]
        self.assertEqual(state, "cancelled")
        self.assertEqual(audit, 1)

    def test_cancel_rejects_publisher_claimed_deployment(self):
        self.create_deployment("publishing")
        from fastapi import HTTPException
        with self.assertRaises(HTTPException) as caught:
            cancel_deployment_record(self.customer_id, str(self.user_id), self.deployment_id)
        self.assertEqual(caught.exception.status_code, 409)

    def test_retry_creates_new_attempt_with_lineage_and_audit(self):
        self.create_deployment("failed")
        result = retry_deployment_record(
            self.customer_id, str(self.user_id), self.deployment_id, "retry-" + uuid4().hex[:12]
        )
        self.assertEqual(result["status"], "validated")
        self.assertEqual(result["retry_of_deployment_id"], str(self.deployment_id))
        with psycopg.connect(**self.settings) as db:
            row = db.execute(
                """SELECT retry_of_deployment_id,status::text FROM picho.deployments
                   WHERE id=%s""",
                (result["id"],),
            ).fetchone()
            audit = db.execute(
                """SELECT count(*) FROM picho.audit_events
                   WHERE customer_id=%s AND action='deployment.retry' AND resource_id=%s""",
                (self.customer_id, result["id"]),
            ).fetchone()[0]
        self.assertEqual(str(row[0]), str(self.deployment_id))
        self.assertEqual(row[1], "validated")
        self.assertEqual(audit, 1)

    def test_retry_idempotency_returns_same_attempt(self):
        self.create_deployment("failed")
        key = "retry-" + uuid4().hex[:12]
        first = retry_deployment_record(self.customer_id, str(self.user_id), self.deployment_id, key)
        second = retry_deployment_record(self.customer_id, str(self.user_id), self.deployment_id, key)
        self.assertEqual(first["id"], second["id"])
        with psycopg.connect(**self.settings) as db:
            count = db.execute(
                """SELECT count(*) FROM picho.deployments
                   WHERE customer_id=%s AND idempotency_key=%s""",
                (self.customer_id, key),
            ).fetchone()[0]
        self.assertEqual(count, 1)

if __name__ == "__main__":
    unittest.main()
