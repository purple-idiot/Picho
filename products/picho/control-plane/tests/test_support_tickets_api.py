import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.auth import issue_access_token
from app.main import app


class SupportTicketApiTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "PICHO_BOOTSTRAP_EMAIL": "operator@example.test",
            "PICHO_BOOTSTRAP_PASSWORD": "operator-test-password",
            "PICHO_AUTH_SECRET": "test-only-secret-with-at-least-32-bytes",
        })
        self.env.start()
        self.session_validation = patch("app.auth.validate_session")
        self.session_validation.start()
        self.client = TestClient(app)
        self.tenant_id = str(uuid4())
        self.customer_token = issue_access_token(
            "customer@example.test", "customer",
            "test-only-secret-with-at-least-32-bytes", tenant_id=self.tenant_id)
        self.operator_token = issue_access_token(
            "operator@example.test", "operator",
            "test-only-secret-with-at-least-32-bytes")

    def tearDown(self):
        self.client.close()
        self.session_validation.stop()
        self.env.stop()

    def test_customer_can_create_ticket_in_own_tenant(self):
        ticket_id = str(uuid4())
        with patch("app.main.create_ticket", return_value={
            "id": ticket_id, "tenant_id": self.tenant_id, "subject": "Website is unavailable"
        }) as create:
            response = self.client.post("/api/v1/customer/tickets",
                headers={"Authorization": "Bearer " + self.customer_token},
                json={"subject": "Website is unavailable", "category": "website",
                      "priority": "high", "body": "The homepage returns an error."})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["id"], ticket_id)
        create.assert_called_once_with(self.tenant_id, "customer@example.test",
            "Website is unavailable", "website", "high", "The homepage returns an error.")

    def test_ticket_creation_reports_missing_sla_configuration(self):
        with patch("app.main.create_ticket", side_effect=ValueError(
                "sla_policy_not_configured_for_priority")):
            response = self.client.post("/api/v1/customer/tickets",
                headers={"Authorization": "Bearer " + self.customer_token},
                json={"subject": "Website is unavailable", "category": "website",
                      "priority": "high", "body": "The homepage returns an error."})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"], "sla_policy_not_configured_for_priority")

    def test_customer_ticket_detail_is_tenant_scoped(self):
        ticket_id = uuid4()
        with patch("app.main.get_ticket", return_value=None) as get_ticket:
            response = self.client.get("/api/v1/customer/tickets/" + str(ticket_id),
                headers={"Authorization": "Bearer " + self.customer_token})
        self.assertEqual(response.status_code, 404)
        get_ticket.assert_called_once_with(ticket_id, tenant_id=self.tenant_id, include_internal=False)

    def test_customer_reply_cannot_request_internal_note(self):
        ticket_id = uuid4()
        with patch("app.main.add_ticket_reply", return_value={"body": "Thanks"}) as add_reply:
            response = self.client.post("/api/v1/customer/tickets/" + str(ticket_id) + "/replies",
                headers={"Authorization": "Bearer " + self.customer_token},
                json={"body": "Here is more information.", "internal_note": True})
        self.assertEqual(response.status_code, 201)
        add_reply.assert_called_once_with(ticket_id, self.tenant_id,
            "customer@example.test", "customer", "Here is more information.", internal_note=False)

    def test_operator_can_update_ticket_assignment_and_priority(self):
        ticket_id = uuid4()
        with patch("app.main.update_ticket", return_value={"id": str(ticket_id), "status": "in_progress"}) as update:
            response = self.client.patch("/api/v1/admin/tickets/" + str(ticket_id),
                headers={"Authorization": "Bearer " + self.operator_token},
                json={"status": "in_progress", "priority": "urgent", "assigned_to": "agent@example.test"})
        self.assertEqual(response.status_code, 200)
        update.assert_called_once_with(ticket_id, status="in_progress", priority="urgent",
            assigned_to="agent@example.test", set_assigned_to=True,
            actor_role="operator", actor_identifier="operator@example.test")

    def test_operator_can_add_internal_note(self):
        ticket_id = uuid4()
        with patch("app.main.add_ticket_reply", return_value={"internal_note": True}) as add_reply:
            response = self.client.post("/api/v1/admin/tickets/" + str(ticket_id) + "/replies",
                headers={"Authorization": "Bearer " + self.operator_token},
                json={"body": "Investigate edge logs.", "internal_note": True})
        self.assertEqual(response.status_code, 201)
        add_reply.assert_called_once_with(ticket_id, None, "operator@example.test",
            "operator", "Investigate edge logs.", internal_note=True)

    def test_customer_cannot_access_admin_ticket_queue(self):
        response = self.client.get("/api/v1/admin/tickets",
            headers={"Authorization": "Bearer " + self.customer_token})
        self.assertEqual(response.status_code, 403)

    def test_operator_cannot_access_customer_ticket_queue(self):
        response = self.client.get("/api/v1/customer/tickets",
            headers={"Authorization": "Bearer " + self.operator_token})
        self.assertEqual(response.status_code, 403)

    def test_ticket_category_and_priority_are_validated(self):
        response = self.client.post("/api/v1/customer/tickets",
            headers={"Authorization": "Bearer " + self.customer_token},
            json={"subject": "Help please", "category": "unknown",
                  "priority": "urgent", "body": "Something is wrong."})
        self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
