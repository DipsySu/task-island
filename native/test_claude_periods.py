import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from claude_source import ClaudeSource, Transcript


class ClaudePeriodsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.projects = self.home / "projects" / "test"
        self.projects.mkdir(parents=True)
        self.owner = str(uuid4())
        self.path = self.projects / (self.owner + ".jsonl")
        self.reader = ClaudeSource(self.home)
        self.now = datetime(2026, 12, 2, 15).timestamp()  # Wednesday
        clock = patch("claude_source.time.time", return_value=self.now)
        clock.start()
        self.addCleanup(clock.stop)

    def append(self, mid, day, amount, path=None, owner=None):
        path = path or self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        usage = None if amount is None else {"input_tokens": amount, "output_tokens": 0}
        row = {"sessionId": owner or self.owner, "timestamp": day + "T10:00:00",
               "type": "assistant", "message": {"id": mid, "model": "claude-test", "usage": usage}}
        with path.open("a") as stream:
            stream.write(json.dumps(row) + "\n")

    def assert_totals(self, snapshot, **expected):
        for period, total in expected.items():
            value = snapshot["periods"][period]
            self.assertEqual(value["total"] if value else None, total, period)

    def test_old_nested_file_calendar_windows_and_warm_poll(self):
        nested = self.projects / self.owner / "subagents" / "team" / "deep" / "agent-a.jsonl"
        self.append("old", "2025-12-02", 8, nested)
        os.utime(nested, (1, 1))
        self.append("monday", "2026-11-30", 4)
        self.append("tuesday", "2026-12-01", 2)
        self.append("today", "2026-12-02", 1)
        self.append("future", "2026-12-03", 200)
        snapshot = self.reader.snapshot()
        self.assert_totals(snapshot, day=1, week=7, month=3, all=15)
        self.assertEqual(snapshot["partialPeriods"], [])
        with patch.object(Transcript, "ingest", side_effect=AssertionError("hot poll read the log")):
            self.assertEqual(self.reader.snapshot()["periods"], snapshot["periods"])

    def test_forked_response_moves_to_first_day_and_retracts_on_removal(self):
        copy_owner = str(uuid4())
        copy_path = self.projects / (copy_owner + ".jsonl")
        self.append("shared", "2026-12-02", 3)
        self.assert_totals(self.reader.snapshot(), day=3, week=3, month=3, all=3)
        self.append("shared", "2026-11-30", 9, copy_path, copy_owner)
        self.reader.discovered = 0
        self.assert_totals(self.reader.snapshot(), day=0, week=9, month=0, all=9)
        self.append("shared", "2026-12-02", 11)
        self.assert_totals(self.reader.snapshot(), day=0, week=11, month=0, all=11)
        copy_path.unlink()
        self.assert_totals(self.reader.snapshot(), day=11, week=11, month=11, all=11)

    def test_partial_only_affects_intersecting_periods_and_keeps_measured_subtotal(self):
        self.append("missing", "2026-11-30", None)
        self.append("known", "2026-12-02", 9)
        snapshot = self.reader.snapshot()
        self.assert_totals(snapshot, day=9, week=9, month=9, all=9)
        self.assertEqual(snapshot["partialPeriods"], ["week", "all"])
        self.append("day-missing", "2026-12-02", None)
        snapshot = self.reader.snapshot()
        self.assert_totals(snapshot, day=9, week=9, month=9, all=9)
        self.assertEqual(snapshot["partialPeriods"], ["day", "week", "month", "all"])
        self.assertIsNone(snapshot["today"]["total"])
        self.append("day-missing", "2026-12-02", 2)
        snapshot = self.reader.snapshot()
        self.assert_totals(snapshot, day=11, week=11, month=11, all=11)
        self.assertEqual(snapshot["partialPeriods"], ["week", "all"])

    def test_no_measured_records_in_installed_empty_and_missing_sources(self):
        self.assert_totals(self.reader.snapshot(), day=0, week=0, month=0, all=0)
        self.append("unknown", "2026-11-30", None)
        self.reader.discovered = 0
        self.assert_totals(self.reader.snapshot(), day=0, week=None, month=0, all=None)
        absent = ClaudeSource(self.home / "missing").snapshot()
        self.assert_totals(absent, day=None, week=None, month=None, all=None)


if __name__ == "__main__":
    unittest.main()
