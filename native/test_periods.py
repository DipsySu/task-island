import unittest
from datetime import date, datetime, timezone
from periods import period_totals
from agent_feed import combine


class CalendarUsageTests(unittest.TestCase):
    def test_local_calendar_crosses_year_and_filters_future(self):
        day = date(2027, 1, 1)  # Friday, same calendar week as December 28.
        samples = {date(2026, 2, 1): {"total": 900}, date(2026, 12, 27): {"total": 90},
                   date(2026, 12, 28): {"total": 30}, day: {"total": 12},
                   date(2027, 1, 2): {"total": 3}}
        data = period_totals(samples, day)
        self.assertEqual({k: v["total"] for k, v in data.items()},
                         {"day": 12, "week": 42, "month": 12, "all": 1032})

    def test_empty_unknown_and_optional_fields(self):
        day = date(2026, 3, 15)
        self.assertEqual(period_totals({}, day)["all"]["total"], 0)
        stats = period_totals({day: None, date(2026, 3, 5): {"total": 4}}, day)
        self.assertIsNone(stats["day"])
        self.assertEqual(stats["month"]["total"], 4)
        self.assertIsNone(stats["all"]["cached"])

    def test_totals_and_partial_coverage_are_per_period(self):
        now = datetime(2026, 11, 30, 18, tzinfo=timezone.utc).astimezone()
        codex_periods = {k: {"total": n} for k, n in zip(("day","week","month","all"), (1, 2, 3, 4))}
        codex = {"tasks": [], "usage": {"today": {"total": 1}, "periods": codex_periods}}
        read = {key: {"status": "ready", "tasks": [], "today": {"total": 1}, "periods": codex_periods}
                for key in ("grok", "agy", "claude")}
        read["grok"] = {**read["grok"], "status": "partial", "partialPeriods": ["all"]}
        result = combine(codex, read, now)
        self.assertEqual(result["usage"]["today"], result["usage"]["periods"]["day"])
        self.assertEqual(result["usage"]["partialPeriods"], ["all"])
        self.assertEqual(result["usage"]["periods"]["all"]["total"], 16)
        self.assertTrue(all(key in result["usage"]["rangeLabels"] for key in codex_periods))

    def test_old_source_never_masquerades_as_all_time(self):
        data = combine({"tasks": [], "usage": {"today": {"total": 10}}}, {})
        self.assertEqual(data["usage"]["today"]["total"], 10)
        self.assertIsNone(data["usage"]["periods"]["all"])


if __name__ == "__main__":
    unittest.main()
