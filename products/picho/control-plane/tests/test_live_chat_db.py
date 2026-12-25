"""PostgreSQL persistence and tenant isolation tests for live chat."""
import os
import unittest
from uuid import UUID, uuid4

import psycopg

from app.live_chat import (
    add_live_chat_message, consume_live_chat_socket_ticket,
    create_or_get_customer_conversation, get_live_chat_conversation,
    issue_live_chat_socket_ticket, list_live_chat_conversations,
    list_live_chat_messages_after, update_live_chat_conversation,
)


@unittest.skipUnless(os.getenv("PICHO_RUN_DB_INTEGRATION") == "1",
                     "requires dedicated PostgreSQL integration job")
class LiveChatDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tenant_a = str(uuid4())
        cls.tenant_b = str(uuid4())
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO picho_tenants (id,name,slug) VALUES (%s,%s,%s),(%s,%s,%s)",
                    (cls.tenant_a, "Live Chat Test A", "live-chat-" + cls.tenant_a[:8],
                     cls.tenant_b, "Live Chat Test B", "live-chat-" + cls.tenant_b[:8]),
                )

    @classmethod
    def tearDownClass(cls):
        with psycopg.connect(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            dbname=os.getenv("PGDATABASE", "picho"),
            user=os.getenv("PGUSER", "picho"),
            password=os.getenv("PGPASSWORD", ""),
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute("DELETE FROM picho_tenants WHERE id IN (%s,%s)",
                               (cls.tenant_a, cls.tenant_b))

    def test_conversation_message_and_one_time_socket_ticket(self):
        conversation = create_or_get_customer_conversation(
            self.tenant_a, "live-customer@example.test")
        conversation_id = UUID(conversation["id"])
        try:
            same = create_or_get_customer_conversation(
                self.tenant_a, "live-customer@example.test")
            self.assertEqual(same["id"], conversation["id"])
            self.assertIsNone(get_live_chat_conversation(
                conversation_id, tenant_id=self.tenant_b))
            self.assertIsNone(issue_live_chat_socket_ticket(
                conversation_id, "other@example.test", "customer", self.tenant_b))
            token = issue_live_chat_socket_ticket(
                conversation_id, "live-customer@example.test", "customer", self.tenant_a)
            self.assertIsNotNone(token)
            ticket = consume_live_chat_socket_ticket(token)
            self.assertEqual(ticket["principal_role"], "customer")
            self.assertEqual(ticket["tenant_id"], self.tenant_a)
            self.assertIsNone(consume_live_chat_socket_ticket(token))

            first = add_live_chat_message(
                conversation_id, "live-customer@example.test", "customer",
                "Hello Picho Support", self.tenant_a)
            second = add_live_chat_message(
                conversation_id, "operator@example.test", "operator",
                "We are here to help.")
            self.assertGreater(second["sequence_id"], first["sequence_id"])
            messages = list_live_chat_messages_after(conversation_id, first["sequence_id"])
            self.assertEqual([item["body"] for item in messages], ["We are here to help."])
            detail = get_live_chat_conversation(conversation_id, tenant_id=self.tenant_a)
            self.assertEqual(len(detail["messages"]), 2)
            self.assertEqual(detail["status"], "waiting_customer")
            self.assertEqual(len(list_live_chat_conversations(status="waiting_customer")), 1)
            update_live_chat_conversation(conversation_id, status="closed")
            with self.assertRaisesRegex(ValueError, "live_chat_conversation_closed"):
                add_live_chat_message(
                    conversation_id, "live-customer@example.test", "customer",
                    "Are you there?", self.tenant_a)
            next_conversation = create_or_get_customer_conversation(
                self.tenant_a, "live-customer@example.test")
            self.assertNotEqual(next_conversation["id"], conversation["id"])
        finally:
            with psycopg.connect(
                host=os.getenv("PGHOST", "127.0.0.1"),
                port=int(os.getenv("PGPORT", "5432")),
                dbname=os.getenv("PGDATABASE", "picho"),
                user=os.getenv("PGUSER", "picho"),
                password=os.getenv("PGPASSWORD", ""),
            ) as connection:
                with connection.cursor() as cursor:
                    cursor.execute("DELETE FROM picho_tenants WHERE id=%s", (self.tenant_a,))


if __name__ == "__main__":
    unittest.main()
