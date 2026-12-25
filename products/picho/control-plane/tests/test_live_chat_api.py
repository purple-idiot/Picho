import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.auth import issue_access_token
from app.main import app


class LiveChatApiTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "PICHO_AUTH_SECRET": "test-only-secret-with-at-least-32-bytes",
        })
        self.env.start()
        self.session_validation = patch("app.auth.validate_session")
        self.session_validation.start()
        self.client = TestClient(app)
        self.tenant_id = str(uuid4())
        secret = "test-only-secret-with-at-least-32-bytes"
        self.customer = issue_access_token(
            "customer@example.test", "customer", secret, tenant_id=self.tenant_id)
        self.operator = issue_access_token("operator@example.test", "operator", secret)
        self.headers = {"Authorization": "Bearer " + self.customer}
        self.admin_headers = {"Authorization": "Bearer " + self.operator}
        self.conversation_id = str(uuid4())
        self.conversation = {
            "id": self.conversation_id, "tenant_id": self.tenant_id,
            "customer_email": "customer@example.test", "status": "open",
            "messages": [{"sequence_id": 4, "body": "Hello"}],
        }

    def tearDown(self):
        self.client.close()
        self.session_validation.stop()
        self.env.stop()

    def test_customer_starts_tenant_scoped_chat_and_receives_one_time_socket_ticket(self):
        with patch("app.main.create_or_get_customer_conversation",
                   return_value=self.conversation) as create,              patch("app.main.issue_live_chat_socket_ticket", return_value="one-time-secret") as issue,              patch("app.main.get_live_chat_conversation", return_value=self.conversation):
            response = self.client.post("/api/v1/customer/live-chat/session", headers=self.headers)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["socket_token"], "one-time-secret")
        self.assertEqual(response.json()["last_sequence"], 4)
        create.assert_called_once_with(self.tenant_id, "customer@example.test")
        issue.assert_called_once()

    def test_customer_cannot_read_operator_chat_queue(self):
        response = self.client.get("/api/v1/admin/live-chat/conversations", headers=self.headers)
        self.assertEqual(response.status_code, 403)

    def test_operator_can_list_and_connect_chat(self):
        with patch("app.main.list_live_chat_conversations", return_value=[self.conversation]):
            response = self.client.get("/api/v1/admin/live-chat/conversations",
                                       headers=self.admin_headers)
        self.assertEqual(response.status_code, 200)
        with patch("app.main.get_live_chat_conversation", return_value=self.conversation),              patch("app.main.update_live_chat_conversation", return_value=self.conversation),              patch("app.main.issue_live_chat_socket_ticket", return_value="operator-socket-token"):
            connected = self.client.post(
                f"/api/v1/admin/live-chat/conversations/{self.conversation_id}/connect",
                headers=self.admin_headers)
        self.assertEqual(connected.status_code, 200)
        self.assertEqual(connected.json()["socket_token"], "operator-socket-token")

    def test_operator_can_close_chat(self):
        closed = {**self.conversation, "status": "closed"}
        with patch("app.main.update_live_chat_conversation", return_value=closed):
            response = self.client.patch(
                f"/api/v1/admin/live-chat/conversations/{self.conversation_id}",
                headers=self.admin_headers, json={"status": "closed"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "closed")

    def test_socket_ticket_is_single_use_and_customer_messages_are_tenant_scoped(self):
        ticket = {
            "conversation_id": self.conversation_id,
            "principal_email": "customer@example.test",
            "principal_role": "customer", "tenant_id": self.tenant_id,
        }
        message = {
            "id": str(uuid4()), "sequence_id": 5,
            "author_email": "customer@example.test", "author_role": "customer",
            "body": "Can someone help?", "created_at": "2026-12-23T00:00:00Z",
        }
        with patch("app.main.consume_live_chat_socket_ticket", return_value=ticket),              patch("app.main.get_live_chat_conversation", return_value=self.conversation),              patch("app.main.add_live_chat_message") as add,              patch("app.main.list_live_chat_messages_after", side_effect=[[message], []]):
            with self.client.websocket_connect(
                "/api/v1/live-chat/ws?token=single-use&after=4") as socket:
                self.assertEqual(socket.receive_json()["type"], "connected")
                socket.send_json({"type": "message", "body": "Can someone help?"})
                self.assertEqual(socket.receive_json()["type"], "accepted")
                event = socket.receive_json()
                self.assertEqual(event["type"], "message")
                self.assertEqual(event["message"]["sequence_id"], 5)
        add.assert_called_once_with(
            __import__("uuid").UUID(self.conversation_id), "customer@example.test",
            "customer", "Can someone help?", self.tenant_id)

    def test_invalid_socket_ticket_is_rejected(self):
        with patch("app.main.consume_live_chat_socket_ticket", return_value=None):
            with self.assertRaises(Exception):
                with self.client.websocket_connect("/api/v1/live-chat/ws?token=expired"):
                    pass


if __name__ == "__main__":
    unittest.main()
