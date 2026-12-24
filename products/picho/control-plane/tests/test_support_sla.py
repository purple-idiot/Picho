import unittest
from datetime import date, datetime, time, timezone

from app.support_sla import add_business_minutes, business_seconds_between, normalize_schedule


class SupportSlaDeadlineTests(unittest.TestCase):
    def setUp(self):
        self.hours = {
            0: [(time(9), time(17))],
            1: [(time(9), time(17))],
            2: [(time(9), time(17))],
            3: [(time(9), time(17))],
            4: [(time(9), time(17))],
        }

    def test_deadline_skips_weekend_and_continues_monday(self):
        # Friday 16:00 New York + 120 business minutes -> Monday 10:00.
        result = add_business_minutes(
            datetime(2026, 1, 9, 21, 0, tzinfo=timezone.utc),
            120, "America/New_York", self.hours,
        )
        self.assertEqual(result, datetime(2026, 1, 12, 15, 0, tzinfo=timezone.utc))

    def test_deadline_skips_local_holiday(self):
        result = add_business_minutes(
            datetime(2026, 1, 16, 21, 0, tzinfo=timezone.utc),
            120, "America/New_York", self.hours,
            holidays={date(2026, 1, 19)},
        )
        self.assertEqual(result, datetime(2026, 1, 20, 15, 0, tzinfo=timezone.utc))

    def test_start_outside_business_hours_advances_to_next_opening(self):
        result = add_business_minutes(
            datetime(2026, 1, 12, 23, 0, tzinfo=timezone.utc),
            60, "America/New_York", self.hours,
        )
        self.assertEqual(result, datetime(2026, 1, 13, 15, 0, tzinfo=timezone.utc))

    def test_split_shift_skips_lunch_break(self):
        hours = {0: [(time(9), time(12)), (time(13), time(17))]}
        result = add_business_minutes(
            datetime(2026, 1, 12, 16, 0, tzinfo=timezone.utc),
            120, "America/New_York", hours,
        )
        self.assertEqual(result, datetime(2026, 1, 12, 19, 0, tzinfo=timezone.utc))

    def test_dst_spring_forward_uses_local_wall_clock_hours(self):
        hours = {6: [(time(1), time(4))]}
        result = add_business_minutes(
            datetime(2026, 3, 8, 6, 0, tzinfo=timezone.utc),
            120, "America/New_York", hours,
        )
        self.assertEqual(result, datetime(2026, 3, 8, 8, 0, tzinfo=timezone.utc))

    def test_rejects_naive_start_and_overlapping_intervals(self):
        with self.assertRaisesRegex(ValueError, "timezone_aware"):
            add_business_minutes(datetime(2026, 1, 12, 9), 60, "UTC", self.hours)
        with self.assertRaisesRegex(ValueError, "overlap"):
            normalize_schedule({0: [(time(9), time(13)), (time(12), time(17))]})

    def test_pause_accounting_counts_only_open_business_time(self):
        result = business_seconds_between(
            datetime(2026, 1, 9, 21, 0, tzinfo=timezone.utc),  # Friday 16:00 New York
            datetime(2026, 1, 12, 15, 0, tzinfo=timezone.utc), # Monday 10:00 New York
            "America/New_York", self.hours,
        )
        self.assertEqual(result, 2 * 60 * 60)

    def test_pause_accounting_excludes_holidays_and_closed_days(self):
        result = business_seconds_between(
            datetime(2026, 1, 16, 21, 0, tzinfo=timezone.utc),
            datetime(2026, 1, 20, 15, 0, tzinfo=timezone.utc),
            "America/New_York", self.hours,
            holidays={date(2026, 1, 19)},
        )
        self.assertEqual(result, 2 * 60 * 60)

    def test_rejects_unknown_timezone_and_empty_calendar(self):
        with self.assertRaisesRegex(ValueError, "iana_timezone"):
            add_business_minutes(datetime.now(timezone.utc), 30, "Not/AZone", self.hours)
        with self.assertRaisesRegex(ValueError, "no_open_hours"):
            normalize_schedule({})


if __name__ == "__main__":
    unittest.main()
