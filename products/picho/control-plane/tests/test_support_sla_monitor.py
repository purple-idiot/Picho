import unittest

from app.support_sla_monitor import rule_is_due


class SupportSlaEscalationRuleTests(unittest.TestCase):
    def test_warning_fires_only_inside_configured_business_minute_window(self):
        self.assertFalse(rule_is_due("before_deadline", 15, 16 * 60))
        self.assertTrue(rule_is_due("before_deadline", 15, 15 * 60))
        self.assertTrue(rule_is_due("before_deadline", 15, 60))
        self.assertFalse(rule_is_due("before_deadline", 15, 0))
        self.assertFalse(rule_is_due("before_deadline", 15, -60))

    def test_escalation_fires_only_after_configured_business_time_has_elapsed(self):
        self.assertFalse(rule_is_due("after_breach", 10, -9 * 60))
        self.assertTrue(rule_is_due("after_breach", 10, -10 * 60))
        self.assertTrue(rule_is_due("after_breach", 10, -30 * 60))
        self.assertFalse(rule_is_due("after_breach", 10, 60))

    def test_unknown_trigger_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "unsupported"):
            rule_is_due("immediately", 5, 0)


if __name__ == "__main__":
    unittest.main()
