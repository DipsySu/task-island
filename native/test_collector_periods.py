"""Calendar attribution and warm-cache regressions for archived Codex rollouts."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from collector import Collector, HISTORY_VERSION, signature


class HistoryWindowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "codex"
        self.cache = Path(self.tmp.name) / "index"
        self.now = datetime(2026, 12, 2, 19)
        self.collector = Collector(self.home, self.cache)

    def path(self, archived=False):
        folder = self.home / ("archived_sessions" if archived else "sessions/2026/11/01")
        folder.mkdir(parents=True, exist_ok=True)
        tid = str(uuid4())
        return tid, folder / ("rollout-test-" + tid + ".jsonl")

    def event(self, path, dt, kind, **payload):
        with path.open("a") as stream:
            stream.write(json.dumps(dict(timestamp=dt.astimezone().isoformat(), type=kind, payload=payload)) + "\n")
        os.utime(path, (dt.timestamp(), dt.timestamp()))

    def modern(self, path, dt, count, tid, rid):
        usage = dict(input_tokens=count - 1, output_tokens=1, cache_write_input_tokens=1, total_tokens=count)
        self.event(path, dt, "token_usage_record", thread_id=tid, turn_id="live", response_id=rid, usage=usage)

    def snap(self, collector=None, settled=True):
        collector = collector or self.collector
        with patch("collector.time.time", return_value=self.now.timestamp()):
            data = collector.snapshot()["usage"]
            if settled and collector.history.worker:
                collector.history.worker.join(timeout=5)
                self.assertFalse(collector.history.worker.is_alive())
                data = collector.snapshot()["usage"]
        return data

    @staticmethod
    def amounts(data):
        return [data["periods"][p]["total"] for p in ("day","week","month","all")]

    def test_missing_codex_source_is_unmeasured(self):
        usage = self.snap()
        self.assertEqual(usage["partialPeriods"], ["day", "week", "month", "all"])
        self.assertTrue(all(value is None for value in usage["periods"].values()))

    def test_unmeasured_responses_are_independent_and_real_zero_is_measured(self):
        tid, path = self.path()
        def write(rid, raw):
            self.event(path, self.now, "token_usage_record", thread_id=tid,
                       turn_id="turn", response_id=rid, usage=raw)

        write("a", {})
        write("b", {"total_tokens": False, "input_tokens": -1})
        first = self.snap()
        self.assertIsNone(first["today"])
        self.assertTrue(all(v is None for v in first["periods"].values()))
        self.assertEqual(first["partialPeriods"], ["day", "week", "month", "all"])

        write("a", {"total_tokens": 19, "input_tokens": 10, "output_tokens": 1})
        mixed = self.snap()
        self.assertEqual(self.amounts(mixed), [19] * 4)  # Keep the source-provided total.
        self.assertEqual(mixed["partialPeriods"], first["partialPeriods"])
        write("b", {"input_tokens": 0, "output_tokens": 0})
        write("a", {})  # A replay cannot retract a measured response.
        resolved = self.snap()
        self.assertEqual(self.amounts(resolved), [19] * 4)
        self.assertEqual(resolved["partialPeriods"], [])

    def test_late_archive_measurement_keeps_first_date_across_cache_restart(self):
        tid, path = self.path(True)
        original = self.now - timedelta(days=40)
        self.modern(path, original, 5, tid, "already-measured")
        self.event(path, original, "token_usage_record", thread_id=tid, response_id="late", usage=None)
        # An index written by the previous collector has no coverage information.
        self.cache.mkdir()
        old_day = dict(input=3, cached=0, output=2, reasoning=0, total=5, cacheWrite=0)
        (self.cache / tid).write_text(json.dumps({"sig": signature(path), "days": {original.date().isoformat(): old_day}}))
        before = self.snap()
        self.assertEqual(self.amounts(before), [0, 0, 0, 5])
        self.assertEqual(before["partialPeriods"], ["all"])
        self.assertEqual(json.loads((self.cache / tid).read_text())["version"], HISTORY_VERSION)
        with patch("collector.archived_days", side_effect=AssertionError("cold cache on restart")):
            self.assertEqual(self.snap(Collector(self.home, self.cache)), before)

        self.modern(path, self.now, 41, tid, "late")
        self.modern(path, self.now, 41, tid, "late")
        # Keep the file out of the live set, so the cold archive reader handles the backfill.
        os.utime(path, (original.timestamp(), original.timestamp()))
        self.collector.history.scanned = -1
        after = self.snap()
        self.assertEqual(self.amounts(after), [0, 0, 0, 46])
        self.assertEqual(after["partialPeriods"], [])
        self.assertEqual(self.snap(Collector(self.home, self.cache)), after)

    def test_archives_calendar_cache_restart_and_replacement(self):
        tid, old = self.path(True)
        for ago, count in ((35, 100), (2, 20), (1, 5)):
            dt = self.now - timedelta(days=ago)
            self.modern(old, dt, count, tid, "reply-" + str(ago))
        thread, live = self.path()
        self.modern(live, self.now, 8, thread, "reply-today")
        # A cold archive older than the live projection's cutoff spans month and week boundaries.
        ts = (self.now - timedelta(days=1, minutes=1)).timestamp()
        os.utime(old, (ts, ts))
        data = self.snap()
        self.assertEqual(self.amounts(data), [8, 33, 13, 133])
        self.assertEqual(data["partialPeriods"], [])
        self.assertEqual(data["today"]["cacheWrite"], 1)
        self.assertEqual(data["periods"]["all"]["cacheWrite"], 4)
        self.assertNotIn("reply-", (self.cache / tid).read_text())
        other = Collector(self.home, self.cache)
        with patch("collector.archived_days", side_effect=AssertionError("cache miss")):
            self.assertEqual(self.amounts(self.snap(other)), [8, 33, 13, 133])
        self.assertIsNone(other.history.worker)
        self.modern(old, self.now - timedelta(days=1), 7, tid, "late")
        os.utime(old, (ts, ts))
        other.history.scanned = -1
        self.assertEqual(self.amounts(self.snap(other)), [8, 40, 20, 140])

    @unittest.skipUnless(shutil.which("zstd"), "needs zstd to create a compressed fixture")
    def test_compression_duplicate_and_unavailable_decoder(self):
        tid, raw = self.path(True)
        stamp = self.now - timedelta(days=9)
        self.modern(raw, stamp, 30, tid, "a")
        compressed = raw.with_suffix(".jsonl.zst")
        with compressed.open("wb") as out:
            subprocess.run(["zstd", "-qc", "--", str(raw)], stdout=out, check=True)
        os.utime(compressed, (stamp.timestamp(), stamp.timestamp()))
        self.assertEqual(self.amounts(self.snap()), [0, 0, 0, 30])
        raw.unlink()
        self.collector.history.scanned = -1
        self.assertEqual(self.amounts(self.snap()), [0, 0, 0, 30])
        empty = Collector(self.home, self.cache / "other")
        with patch("collector.subprocess.Popen", side_effect=OSError):
            data = self.snap(empty)
        self.assertEqual(data["partialPeriods"], ["all"])
        self.assertIsNone(data["periods"]["all"])

    def test_fork_rewritten_owner_legacy_and_modern_dedup(self):
        tid, path = self.path(True)
        stamp = self.now - timedelta(days=7)
        created = stamp.timestamp()
        self.event(path, stamp, "session_meta", id=tid, forked_from_id=str(uuid4()), timestamp=stamp.astimezone().isoformat())
        self.event(path, stamp, "event_msg", type="task_started", turn_id="parent", started_at=created - 300)
        # July-era Codex rewrites thread_id even on parent events while replaying a user fork.
        self.event(path, stamp, "event_msg", type="item_completed", thread_id=tid, turn_id="parent")
        def legacy(total, last):
            self.event(path, stamp, "event_msg", type="token_count", info=dict(
                total_token_usage=dict(input_tokens=total, total_tokens=total, cache_write_input_tokens=total//2),
                last_token_usage=dict(input_tokens=last, total_tokens=last, cache_write_input_tokens=last//2)))
        legacy(200, 200)
        self.event(path, stamp, "event_msg", type="task_started", turn_id="new", started_at=created + 60)
        legacy(218, 10)  # multiple native responses since the last inherited counter
        legacy(218, 10)
        self.event(path, stamp, "event_msg", type="task_started", turn_id="live", started_at=created + 90)
        legacy(230, 20)
        self.modern(path, stamp, 15, tid, "new")
        self.modern(path, stamp, 15, tid, "new")
        result = self.snap()
        self.assertEqual(self.amounts(result), [0, 0, 0, 33])
        self.assertEqual(result["periods"]["all"]["cacheWrite"], 10)


if __name__ == "__main__":
    unittest.main()
