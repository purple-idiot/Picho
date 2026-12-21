"""PH-06.2 operator-led customer provisioning tests."""
import unittest
from uuid import uuid4

import psycopg
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.main import (
    CustomerProvisionRequest,
    app,
    current_user,
    provision_customer_record,
)
from app.migrate import apply_migrations, connection_settings
from app.security import hash_password, verify_password

ADMIN = {
    "id": "99999999-9999-4999-8999-999999999999",
    "email": "platform-admin@example.test",
    "display_name": "Platform Admin",
    "is_platform_admin": True,
}
NON_ADMIN = dict(ADMIN, is_platform_admin=False)


class PH062CustomerProvisioningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        apply_migrations()
        cls.settings = connection_settings()

    def setUp(self):
        self.plan_id = uuid4()
        self.owner_id = uuid4()
        self.customer_ids = []
        self.settings = connection_settings()
        with psycopg.connect(**self.settings) as db:
            db.execute(
                """INSERT INTO picho.users(id,email,password_hash,display_name,is_platform_admin)
                   VALUES (%s,%s,'unused-admin-test-hash','PH062 Admin',TRUE)""",
                (ADMIN["id"], ADMIN["email"]),
            )
            db.execute(
                """INSERT INTO picho.hosting_plans
                   (id,slug,name,mode,cpu_millicores,memory_mb,storage_mb,bandwidth_gb)
                   VALUES (%s,%s,'PH062 Shared Static','shared',500,512,1024,100)""",
                (self.plan_id, "ph062-" + self.plan_id.hex[:12]),
            )

    def tearDown(self):
        with psycopg.connect(**self.settings) as db:
            for customer_id in self.customer_ids:
                db.execute("DELETE FROM picho.hosting_services WHERE customer_id=%s", (customer_id,))
                db.execute("DELETE FROM picho.customers WHERE id=%s", (customer_id,))
            db.execute("DELETE FROM picho.users WHERE id=%s", (self.owner_id,))
            db.execute("DELETE FROM picho.users WHERE id=%s", (ADMIN["id"],))
            db.execute("DELETE FROM picho.hosting_plans WHERE id=%s", (self.plan_id,))
        app.dependency_overrides.clear()

    def payload(self, **overrides):
        values = {
            "name": "Beta Customer",
            "slug": "beta-" + uuid4().hex[:10],
            "owner_email": f"{uuid4().hex}@example.test",
            "owner_display_name": "Beta Owner",
            "owner_password": "correct-horse-battery-123",
            "hosting_plan_id": self.plan_id,
        }
        values.update(overrides)
        return CustomerProvisionRequest(**values)

    def test_provision_creates_customer_owner_service_and_audit_atomically(self):
        payload = self.payload()
        result = provision_customer_record(payload, ADMIN["id"])
        customer_id = result["customer"]["id"]
        self.customer_ids.append(customer_id)
        self.assertEqual(result["owner"]["role"], "owner")
        self.assertTrue(result["owner"]["account_created"])
        self.assertEqual(result["hosting_service"]["status"], "active")
        self.assertEqual(result["hosting_service"]["isolation"], "container")
        self.assertEqual(result["onboarding"]["method"], "operator_led")
        self.assertFalse(result["onboarding"]["customer_console_enabled"])

        with psycopg.connect(**self.settings) as db:
            membership = db.execute(
                """SELECT m.role::text,u.email,u.password_hash
                   FROM picho.customer_memberships m
                   JOIN picho.users u ON u.id=m.user_id
                   WHERE m.customer_id=%s""",
                (customer_id,),
            ).fetchone()
            audit = db.execute(
                """SELECT count(*) FROM picho.audit_events
                   WHERE customer_id=%s AND actor_user_id=%s
                     AND action='customer.provision'""",
                (customer_id, ADMIN["id"]),
            ).fetchone()[0]
        self.assertEqual(membership[0], "owner")
        self.assertEqual(membership[1], str(payload.owner_email).lower())
        self.assertTrue(verify_password(payload.owner_password, membership[2]))
        self.assertEqual(audit, 1)

    def test_existing_user_is_added_without_password_reset(self):
        password_hash = hash_password("existing-owner-password-123")
        with psycopg.connect(**self.settings) as db:
            db.execute(
                """INSERT INTO picho.users(id,email,password_hash,display_name)
                   VALUES (%s,%s,%s,'Existing Owner')""",
                (self.owner_id, f"{self.owner_id.hex}@example.test", password_hash),
            )
        payload = self.payload(
            owner_email=f"{self.owner_id.hex}@example.test",
            owner_password=None,
        )
        result = provision_customer_record(payload, ADMIN["id"])
        self.customer_ids.append(result["customer"]["id"])
        self.assertFalse(result["owner"]["account_created"])
        self.assertEqual(result["owner"]["user_id"], str(self.owner_id))
        with psycopg.connect(**self.settings) as db:
            stored_hash = db.execute(
                "SELECT password_hash FROM picho.users WHERE id=%s", (self.owner_id,)
            ).fetchone()[0]
        self.assertEqual(stored_hash, password_hash)

    def test_duplicate_customer_slug_is_rejected(self):
        payload = self.payload()
        first = provision_customer_record(payload, ADMIN["id"])
        self.customer_ids.append(first["customer"]["id"])
        with self.assertRaises(HTTPException) as caught:
            provision_customer_record(self.payload(slug=payload.slug), ADMIN["id"])
        self.assertEqual(caught.exception.status_code, 409)

    def test_inactive_plan_is_rejected(self):
        with psycopg.connect(**self.settings) as db:
            db.execute("UPDATE picho.hosting_plans SET is_active=FALSE WHERE id=%s", (self.plan_id,))
        with self.assertRaises(HTTPException) as caught:
            provision_customer_record(self.payload(), ADMIN["id"])
        self.assertEqual(caught.exception.status_code, 404)

    def test_dedicated_plan_is_not_allowed_for_private_beta(self):
        with psycopg.connect(**self.settings) as db:
            db.execute("UPDATE picho.hosting_plans SET mode='dedicated' WHERE id=%s", (self.plan_id,))
        with self.assertRaises(HTTPException) as caught:
            provision_customer_record(self.payload(), ADMIN["id"])
        self.assertEqual(caught.exception.status_code, 400)

    def test_new_owner_requires_initial_password(self):
        with self.assertRaises(HTTPException) as caught:
            provision_customer_record(self.payload(owner_password=None), ADMIN["id"])
        self.assertEqual(caught.exception.status_code, 422)

    def test_non_admin_cannot_call_provisioning_endpoint(self):
        app.dependency_overrides[current_user] = lambda: NON_ADMIN
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/admin/customers/provision",
                json={
                    "name": "Blocked Customer",
                    "slug": "blocked-customer",
                    "owner_email": "blocked@example.test",
                    "owner_display_name": "Blocked",
                    "owner_password": "correct-horse-battery-123",
                    "hosting_plan_id": str(self.plan_id),
                },
            )
        self.assertEqual(response.status_code, 403)

    def test_platform_admin_can_call_provisioning_endpoint(self):
        app.dependency_overrides[current_user] = lambda: ADMIN
        payload = self.payload()
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/admin/customers/provision",
                json={
                    "name": payload.name,
                    "slug": payload.slug,
                    "owner_email": str(payload.owner_email),
                    "owner_display_name": payload.owner_display_name,
                    "owner_password": payload.owner_password,
                    "hosting_plan_id": str(payload.hosting_plan_id),
                },
            )
        self.assertEqual(response.status_code, 201)
        customer_id = response.json()["customer"]["id"]
        self.customer_ids.append(customer_id)


if __name__ == "__main__":
    unittest.main()
