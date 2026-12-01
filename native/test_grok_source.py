import json
import os
import shutil
import tempfile
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path

from grok_source import GrokSource


class GrokSourceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.sid = str(uuid.uuid4())
        self.folder = self.home / "sessions" / "%2FUsers%2Fowner%2Fmy-project" / self.sid
        self.folder.mkdir(parents=True)
        self.clock = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
        self.owners = {self.sid}
        self.source = GrokSource(self.home, lambda: self.clock, lambda _: self.owners)
        self.event_path = self.folder / "events.jsonl"

    def stamp(self, ts):
        return datetime.fromtimestamp(ts, timezone.utc).isoformat()

    def event(self, kind, ts=None, **payload):
        self.append(self.event_path, {"ts": self.stamp(ts or self.clock - 4), "type": kind, **payload})

    def append(self, path, row):
        with path.open("a") as stream:
            stream.write(json.dumps(row) + "\n")

    def native(self, turns):
        data = {"sessionId": self.sid, "session": {"totalTokens": 34567890}, "turns": turns}
        (self.folder / "usage.json").write_text(json.dumps(data))

    def turn(self, number, when, amount):
        return {"turnNumber": number, "endedAt": self.stamp(when), "inputTokens": amount,
                "outputTokens": 4, "cachedReadTokens": 9, "cacheCreationTokens": 0,
                "reasoningTokens": 2, "totalTokens": amount + 4}

    def acp(self, when, key, meter):
        self.append(self.folder / "updates.jsonl",
                    {"timestamp": int(when), "params": {"sessionId": self.sid, "_meta": {"eventId": key},
                     "update": {"sessionUpdate": "turn_completed", "prompt_id": key, "usage": meter}}})

    def test_native_real_contract_and_day_and_fork(self):
        old = self.turn(1, self.clock - 86400, 100)
        first = self.turn(2, self.clock - 100, 200)
        second = self.turn(3, self.clock - 5, 300)
        self.native([old, first, second, second])
        self.acp(self.clock - 5, "m1", second)
        self.event("turn_started")
        self.event("turn_ended", outcome="completed")
        result = self.source.snapshot()
        self.assertEqual(result["today"]["total"], 508)
        self.assertEqual(result["today"]["cached"], 18)
        task = result["tasks"][0]
        self.assertEqual(task["tokens"]["total"], 612)
        self.assertEqual(task["project"], "my-project")
        self.assertEqual(task["status"], "completed")
        (self.folder / "summary.json").write_text(json.dumps({"parent_session_id": str(uuid.uuid4()),
                        "forked_at": self.stamp(self.clock - 80), "session_summary": "PRIVATE TEXT"}))
        split = self.source.snapshot()
        self.assertEqual(split["today"]["total"], 304)
        self.assertNotIn("PRIVATE", json.dumps(split))

    def test_retained_periods_join_native_and_acp_and_move_across_midnight(self):
        # April 1 is Wednesday. Sunday belongs to the prior week and month.
        def ts(month, day, hour=12):
            return datetime(2026, month, day, hour).timestamp()

        self.clock = ts(4, 1)
        self.owners.clear()
        old, mon, wed = ts(3, 29), ts(3, 30), ts(4, 1, 0)
        self.acp(old, "older", {"totalTokens": 13, "usageIsIncomplete": True})
        self.acp(mon, "monday", {"totalTokens": 30})
        self.acp(wed - .5, "wednesday", {"totalTokens": 19})
        self.native([self.turn(1, wed, 16), self.turn(2, ts(4, 2, 4), 90)])
        self.event("turn_ended", mon, outcome="completed")
        self.event("turn_ended", old, outcome="completed")
        for path in self.folder.iterdir():
            os.utime(path, (old, old))
        def amounts(result):
            return [v["total"] for v in result["periods"].values()]
        first = self.source.snapshot()
        self.assertEqual(amounts(first), [20, 50, 20, 63])
        self.assertEqual(first["partialPeriods"], ["all"])
        self.assertEqual(self.source.snapshot(), first)
        self.clock = ts(4, 2, 1)
        self.assertEqual(amounts(self.source.snapshot()), [0, 50, 20, 63])

    def test_historical_unmetered_completions_and_acp_replays(self):
        self.clock = datetime(2026, 4, 1, 12).timestamp()
        old = datetime(2026, 3, 29, 23, 59, 58).timestamp()
        self.acp(old, "replayed", {"totalTokens": 4})
        self.acp(old + 5, "replayed", {"totalTokens": 4})
        self.event("turn_ended", old + 5 * 3600, outcome="completed")
        result = self.source.snapshot()
        self.assertEqual(result["periods"]["month"]["total"], 0)
        self.assertIsNone(result["periods"]["week"])
        self.assertEqual(result["periods"]["all"]["total"], 4)
        self.assertEqual(result["partialPeriods"], ["week", "all"])

    def test_complete_acp_recovers_native_turn_without_a_measurement(self):
        native = self.turn(1, self.clock - 2, 4)
        del native["totalTokens"]
        self.native([native])
        self.acp(self.clock - 1, "same-turn", {"totalTokens": 8})
        r = self.source.snapshot()
        self.assertEqual(r["periods"]["day"]["total"], 8)
        self.assertEqual(r["partialPeriods"], [])

    def test_copied_workspace_joins_same_sessions_by_turn_number(self):
        self.native([self.turn(1, self.clock - 150, 10), self.turn(2, self.clock - 60, 20)])
        clone = self.folder.parent.parent / "elsewhere" / self.sid
        shutil.copytree(self.folder, clone)
        self.native([self.turn(2, self.clock - 60, 20), self.turn(3, self.clock - 10, 30)])
        r = self.source.snapshot()
        self.assertEqual(len(r["tasks"]), 1)
        self.assertEqual(r["tasks"][0]["tokens"]["total"], 72)
        self.assertEqual(r["periods"]["all"]["total"], 72)

    def test_permission_state_and_crashed_producer(self):
        self.event("turn_started")
        self.event("permission_requested", tool_name="write")
        self.event("mcp_init_completed")
        first = self.source.snapshot()["tasks"][0]
        self.assertEqual(first["status"], "waiting")
        self.assertEqual(first["requestId"], self.source.snapshot()["tasks"][0]["requestId"])
        self.event("permission_resolved", tool_name="write")
        self.assertEqual(self.source.snapshot()["tasks"][0]["status"], "running")
        self.event("permission_requested", tool_name="read_file")
        self.event("permission_resolved", tool_name="read_file")
        self.assertIsNone(self.source.snapshot()["tasks"][0]["requestId"])
        self.event("tool_started", tool_name="ask_user_question")
        self.assertEqual(self.source.snapshot()["tasks"][0]["activity"], "需要你回答")
        self.owners.clear()
        self.clock += 200
        self.assertEqual(self.source.snapshot()["tasks"][0]["status"], "stopped")

    def test_old_ledger_fallback_and_no_partial_line_count(self):
        record = {"inputTokens": 35, "outputTokens": 5, "totalTokens": 40, "usageIsIncomplete": True}
        self.acp(self.clock - 3, "r", record)
        self.acp(self.clock - 2, "r", record)
        with (self.folder / "updates.jsonl").open("a") as stream:
            stream.write('{"params":{"update":{"sessionUpdate":"turn_completed"')
        data = self.source.snapshot()
        self.assertEqual(data["status"], "partial")
        self.assertEqual(data["today"]["total"], 40)
        self.assertIsNone(data["today"]["cached"])
        self.assertEqual(data["tasks"][0]["status"], "completed")

    def test_rotation_and_overnight_wait(self):
        stamp = self.clock - 86400 * 2
        self.event("turn_started", stamp)
        self.event("permission_requested", stamp + 1, tool_name="write")
        os.utime(self.event_path, (stamp + 1, stamp + 1))
        self.assertEqual(self.source.snapshot()["tasks"][0]["status"], "waiting")
        rotated = self.folder / "rotated"
        self.event_path.rename(rotated)
        self.event("turn_started")
        self.event("turn_ended", outcome="cancelled")
        row = self.source.snapshot()["tasks"][0]
        self.assertEqual(row["status"], "stopped")
        self.assertIsNone(row["requestId"])

    def test_dedicated_official_title_and_prompt_redaction(self):
        summary = self.folder / "summary.json"
        history = self.folder / "chat_history.jsonl"
        self.append(history, {"type": "system", "content": "system"})
        self.append(history, {"type": "user", "content": [{"type": "text", "text": "workspace metadata"}]})
        self.append(history, {"type": "user", "content": "private request with sensitive specifics"})
        self.append(history, {"type": "reasoning", "content": "details"})
        self.event("turn_started")
        for raw, expected in (("权限通知联调", "权限通知联调"),
                              ("Private request with sensitive…", None),
                              ("执行 `test-args`", None), (None, None)):
            summary.write_text(json.dumps({"generated_title": raw, "session_summary": "private request"}))
            self.assertEqual(self.source.snapshot()["tasks"][0]["name"], expected)
        history.unlink()
        summary.write_text(json.dumps({"generated_title": "Unknown origin"}))
        self.assertIsNone(self.source.snapshot()["tasks"][0]["name"])

    def test_completed_unmetered_turn_is_unknown(self):
        self.event("turn_started")
        self.event("turn_ended", outcome="completed")
        result = self.source.snapshot()
        self.assertEqual(result["status"], "partial")
        self.assertIsNone(result["today"]["total"])
        self.assertIsNone(result["tasks"][0]["tokens"])

    def test_missing_source_distinct_from_no_usage(self):
        src = GrokSource(self.home / "absent", lambda: self.clock, lambda _: set())
        self.assertIsNone(src.snapshot()["today"])
        self.assertEqual(self.source.snapshot()["today"]["total"], 0)


if __name__ == "__main__":
    unittest.main()
