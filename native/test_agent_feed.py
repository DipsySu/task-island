import unittest
from datetime import datetime, timedelta
import time
from agent_feed import AgentReaders, combine, totals


class FeedTests(unittest.TestCase):
    def test_unknown_is_distinct_from_zero_and_cache_is_not_added_again(self):
        claude = dict(input=20, cached=10, cacheWrite=3, output=6, reasoning=4, total=26)
        other = dict(input=4, cached=0, output=1, reasoning=None, total=5)
        aggregate = totals([claude, other, {"total": 0}, None])
        self.assertEqual((aggregate["total"], aggregate["input"], aggregate["output"]), (31, 24, 7))
        self.assertIsNone(aggregate["reasoning"])
        self.assertIsNone(aggregate["cacheWrite"])
        self.assertIsNone(totals([None, {"total": None}]))
        self.assertEqual(totals([{"total": 0}])["total"], 0)

    def test_equal_native_ids_are_separate_and_legacy_codex_id_is_stable(self):
        native_id = "same-id"
        task = {"id": native_id, "status": "waiting", "requestId": "test"}
        codex = {"tasks": [task], "usage": {"today": {"total": 3}}}
        data = combine(codex, {"grok": {"tasks": [task], "status": "ready", "today": {"total": 2}}})
        self.assertEqual([(t["agent"], t["id"]) for t in data["tasks"]],
                         [("codex", native_id), ("grok", "grok:" + native_id)])
        self.assertEqual(data["usage"]["today"]["total"], 5)
        self.assertTrue(data["usage"]["partial"])
        self.assertEqual(len(data["agents"]), 4)
        self.assertEqual(task["id"], native_id)

    def test_readers_do_not_reuse_yesterday_or_stale_status(self):
        r = AgentReaders()
        today = datetime.now().date()
        now = time.monotonic()
        r.readings = {"grok": (today, now, {"status": "ready"}),
                      "agy": (today - timedelta(days=1), now, {}),
                      "claude": (today, now-46, {})}
        self.assertEqual(list(r.current()), ["grok"])
