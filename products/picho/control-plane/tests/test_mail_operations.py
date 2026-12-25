"""Unit tests for mail operations alert threshold evaluation."""
import unittest

from app.mail_operations import build_conditions


class MailOperationsAlertTests(unittest.TestCase):
    def test_dead_letter_jobs_create_critical_alert(self):
        alerts = build_conditions({"dead_jobs": 2})
        self.assertEqual([item["alert_key"] for item in alerts], ["mail-provisioning:dead-letter"])
        self.assertEqual(alerts[0]["severity"], "critical")

    def test_pending_backlog_uses_count_or_age_threshold(self):
        by_count = build_conditions({"pending_jobs": 50, "oldest_pending_seconds": 10})
        self.assertIn("mail-provisioning:pending-backlog", [item["alert_key"] for item in by_count])
        by_age = build_conditions({"pending_jobs": 1, "oldest_pending_seconds": 300})
        self.assertIn("mail-provisioning:pending-backlog", [item["alert_key"] for item in by_age])

    def test_expired_processing_lease_creates_critical_alert(self):
        alerts = build_conditions({"stale_processing_jobs": 1})
        self.assertEqual(alerts[0]["severity"], "critical")
        self.assertIn("expired leases", alerts[0]["title"])

    def test_healthy_queue_has_no_alerts(self):
        self.assertEqual(build_conditions({
            "pending_jobs": 0, "dead_jobs": 0,
            "stale_processing_jobs": 0, "oldest_pending_seconds": 0,
        }), [])


if __name__ == "__main__":
    unittest.main()
