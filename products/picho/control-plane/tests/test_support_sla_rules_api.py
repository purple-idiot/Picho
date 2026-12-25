import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient

from app.auth import issue_access_token
from app.main import app


class SupportSlaRuleAdminApiTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "PICHO_AUTH_SECRET": "test-only-secret-with-at-least-32-bytes",
        })
        self.env.start()
        self.session_validation = patch("app.auth.validate_session")
        self.session_validation.start()
        self.client = TestClient(app)
        secret = "test-only-secret-with-at-least-32-bytes"
        self.operator = issue_access_token("operator@example.test", "operator", secret)
        self.customer = issue_access_token(
            "customer@example.test", "customer", secret, tenant_id=str(uuid4()))
        self.payload = {
            "priority": "high", "metric": "response",
            "trigger_type": "before_deadline",
            "threshold_business_minutes": 15, "escalation_level": 1,
            "enabled": True,
        }

    def tearDown(self):
        self.client.close()
        self.session_validation.stop()
        self.env.stop()

    def test_rule_list_is_operator_only(self):
        rows = [{"id": str(uuid4()), **self.payload}]
        with patch("app.main.list_sla_rules", return_value=rows) as listing:
            denied = self.client.get(
                "/api/v1/admin/support/sla/rules",
                headers={"Authorization": "Bearer " + self.customer})
            allowed = self.client.get(
                "/api/v1/admin/support/sla/rules",
                headers={"Authorization": "Bearer " + self.operator})
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(allowed.json(), rows)
        listing.assert_called_once_with()

    def test_create_rule_and_conflict(self):
        saved = {"id": str(uuid4()), **self.payload}
        headers = {"Authorization": "Bearer " + self.operator}
        with patch("app.main.save_sla_rule", return_value=saved) as save:
            response = self.client.post(
                "/api/v1/admin/support/sla/rules", json=self.payload, headers=headers)
            save.assert_called_once_with(**self.payload, actor_identifier="operator@example.test")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json(), saved)

        with patch("app.main.save_sla_rule", side_effect=psycopg.errors.UniqueViolation("duplicate")):
            conflict = self.client.post(
                "/api/v1/admin/support/sla/rules", json=self.payload, headers=headers)
        self.assertEqual(conflict.status_code, 409)

    def test_update_missing_and_duplicate_rules(self):
        headers = {"Authorization": "Bearer " + self.operator}
        rule_id = uuid4()
        with patch("app.main.save_sla_rule", return_value=None):
            missing = self.client.patch(
                f"/api/v1/admin/support/sla/rules/{rule_id}",
                json=self.payload, headers=headers)
        self.assertEqual(missing.status_code, 404)

        import psycopg
        with patch("app.main.save_sla_rule", side_effect=psycopg.errors.UniqueViolation("duplicate")):
            conflict = self.client.patch(
                f"/api/v1/admin/support/sla/rules/{rule_id}",
                json=self.payload, headers=headers)
        self.assertEqual(conflict.status_code, 409)

    def test_rule_audit_is_operator_only(self):
        events = [{"action": "created", "actor_identifier": "operator@example.test"}]
        with patch("app.main.list_sla_rule_audit", return_value=events) as audit:
            denied = self.client.get(
                "/api/v1/admin/support/sla/rules/audit",
                headers={"Authorization": "Bearer " + self.customer})
            allowed = self.client.get(
                "/api/v1/admin/support/sla/rules/audit?limit=25",
                headers={"Authorization": "Bearer " + self.operator})
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(allowed.json(), events)
        audit.assert_called_once_with(rule_id=None, limit=25)

    def test_rule_input_is_bounded_and_validated(self):
        invalid = {**self.payload, "threshold_business_minutes": 0}
        response = self.client.post(
            "/api/v1/admin/support/sla/rules", json=invalid,
            headers={"Authorization": "Bearer " + self.operator})
        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
