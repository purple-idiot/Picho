import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

from app import support_sla_lifecycle as lifecycle


class FakeCursor:
    def __init__(self, rows=(), rowcount=1):
        self.rows = list(rows)
        self.rowcount = rowcount
        self.statements = []

    def execute(self, query, params=None):
        self.statements.append((query, params))

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None


class SupportSlaLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)
        self.ticket_id = uuid4()
        self.tenant_id = str(uuid4())

    def test_initialization_snapshots_policy_and_deadlines(self):
        policy = {
            "id": uuid4(), "response_target_minutes": 30,
            "resolution_target_minutes": 240,
        }
        deadlines = {
            "business_calendar_id": uuid4(),
            "first_response_due_at": self.now + timedelta(minutes=30),
            "resolution_due_at": self.now + timedelta(minutes=240),
        }
        cursor = FakeCursor()
        with patch.object(lifecycle, "_policy", return_value=policy), \
             patch.object(lifecycle, "_now", return_value=self.now), \
             patch.object(lifecycle, "_deadlines", return_value=deadlines), \
             patch.object(lifecycle, "_audit") as audit:
            lifecycle.initialize_ticket_sla(
                cursor, self.ticket_id, self.tenant_id, "normal", "customer@example.test"
            )
        insert = next(sql for sql, _ in cursor.statements if "INSERT INTO picho_support_ticket_sla" in sql)
        self.assertIn("first_response_due_at", insert)
        self.assertEqual(audit.call_count, 2)

    def test_first_response_is_recorded_once(self):
        cursor = FakeCursor(rowcount=1)
        with patch.object(lifecycle, "_now", return_value=self.now), \
             patch.object(lifecycle, "_audit") as audit:
            lifecycle.record_first_response(cursor, self.ticket_id, "operator@example.test")
        self.assertIn("first_responded_at IS NULL", cursor.statements[0][0])
        audit.assert_called_once()
        cursor.rowcount = 0
        with patch.object(lifecycle, "_now", return_value=self.now), \
             patch.object(lifecycle, "_audit") as audit:
            lifecycle.record_first_response(cursor, self.ticket_id, "operator@example.test")
        audit.assert_not_called()

    def test_waiting_customer_pauses_active_sla(self):
        cursor = FakeCursor(rows=[
            {"state": "active", "paused_at": None, "first_responded_at": self.now,
             "policy_id": uuid4()}
        ])
        with patch.object(lifecycle, "_now", return_value=self.now), \
             patch.object(lifecycle, "_audit") as audit:
            lifecycle.sync_ticket_sla(
                cursor, self.ticket_id, self.tenant_id, "in_progress",
                "waiting_customer", "normal", "normal", "operator", "operator@example.test"
            )
        self.assertTrue(any("state='paused'" in sql for sql, _ in cursor.statements))
        audit.assert_called_once()

    def test_resolution_completes_sla(self):
        cursor = FakeCursor(rows=[
            {"state": "active", "paused_at": None, "first_responded_at": self.now,
             "policy_id": uuid4()}
        ])
        with patch.object(lifecycle, "_now", return_value=self.now), \
             patch.object(lifecycle, "_audit") as audit:
            lifecycle.sync_ticket_sla(
                cursor, self.ticket_id, self.tenant_id, "in_progress",
                "resolved", "normal", "normal", "operator", "operator@example.test"
            )
        self.assertTrue(any("state='completed'" in sql for sql, _ in cursor.statements))
        audit.assert_called_once()

    def test_resume_extends_deadlines_by_paused_interval(self):
        paused_at = self.now - timedelta(hours=2)
        cursor = FakeCursor(rows=[
            {"state": "paused", "paused_at": paused_at,
             "first_responded_at": self.now, "policy_id": uuid4()},
            {"paused_at": paused_at},
            {"business_calendar_id": uuid4()},
        ])
        with patch.object(lifecycle, "_now", return_value=self.now), \
             patch.object(lifecycle, "_calendar", return_value=(uuid4(), "UTC", {}, set())), \
             patch.object(lifecycle, "business_seconds_between", return_value=3600), \
             patch.object(lifecycle, "_audit") as audit:
            lifecycle.sync_ticket_sla(
                cursor, self.ticket_id, self.tenant_id, "waiting_customer",
                "open", "normal", "normal", "customer", "customer@example.test"
            )
        resume_sql = next(sql for sql, _ in cursor.statements if "accumulated_pause_seconds" in sql)
        self.assertIn("INTERVAL '1 second'", resume_sql)
        self.assertEqual(cursor.statements[-1][1][0], 3600)
        audit.assert_called_once()


if __name__ == "__main__":
    unittest.main()
