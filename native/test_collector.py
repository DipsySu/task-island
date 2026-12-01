"""Target the reconciliation boundaries where replay can overbill or silence a real reminder."""
import json
import os
import sqlite3
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from collector import Collector


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.now = datetime.now(timezone.utc)
        self.today = datetime.now().astimezone()
        self.stamp = self.now
        self.tid = str(uuid.uuid4())
        self.turn = str(uuid.uuid4())
        self.path = self.file(self.tid)
        self.c = Collector(self.home)
        self.meta(self.path, self.tid)
        self.event("task_started", turn_id=self.turn)

    def file(self, tid, archived=False):
        base = self.home / ("archived_sessions" if archived else "sessions")
        if not archived:
            base = base / self.today.strftime("%Y/%m/%d")
        base.mkdir(parents=True, exist_ok=True)
        return base / ("rollout-sample-" + tid + ".jsonl")

    def write(self, kind, payload, path=None):
        line = {"timestamp": self.stamp.isoformat(), "type": kind, "payload": payload}
        with (path or self.path).open("a") as f:
            f.write(json.dumps(line, separators=(",", ":")) + "\n")

    def meta(self, path, tid, **params):
        self.write("session_meta", {"id": tid, "cwd": "/local/projects/测试应用", **params}, path)

    def event(self, kind, path=None, **params):
        self.write("event_msg", {"type": kind, **params}, path)

    def item(self, kind, **params):
        self.write("response_item", {"type": kind, **params})

    @staticmethod
    def usage(n):
        return {"input_tokens": n, "cached_input_tokens": n // 2, "output_tokens": 5,
                "reasoning_output_tokens": 1, "total_tokens": n + 5}

    def modern(self, rid="r1", n=20, path=None, tid=None):
        self.write("token_usage_record", {"thread_id": tid or self.tid, "turn_id": self.turn,
                   "response_id": rid, "usage": self.usage(n), "thread_token_usage": self.usage(n)}, path)

    def legacy(self, total, last):
        self.event("token_count", info={"total_token_usage": self.usage(total), "last_token_usage": self.usage(last)})

    def test_cache_write_requires_complete_coverage(self):
        self.event("task_started", turn_id=self.turn)
        self.write("token_usage_record", {"turn_id": self.turn, "response_id": "with-cache",
                                          "usage": {**self.usage(18), "cache_write_input_tokens": 4}})
        first = self.c.snapshot()
        self.assertEqual(first["usage"]["today"]["cacheWrite"], 4)
        self.assertEqual(first["tasks"][0]["tokens"]["cacheWrite"], 4)
        self.modern("no-cache-field", 5)
        mixed = self.c.snapshot()
        self.assertNotIn("cacheWrite", mixed["usage"]["today"])
        self.assertEqual(mixed["usage"]["today"]["total"], 33)

    def test_daily_usage_compaction_midnight_fork_and_archived(self):
        self.stamp = self.today.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(seconds=1)
        self.modern("yesterday", 500)
        self.stamp = self.now
        self.modern()
        self.legacy(100, 20)  # UI context rollovers do not equal thread totals.
        self.modern()  # duplicate
        self.legacy(100, 20)
        child = str(uuid.uuid4())
        child_file = self.file(child, archived=True)
        self.meta(child_file, child, thread_source="subagent", parent_thread_id=self.tid, subagent_history_start_ordinal=2)
        self.modern("r1", 20, child_file, self.tid)  # copied parent prefix
        self.modern("child-only", 10, child_file, child)
        live = self.c.snapshot()
        self.assertEqual(live["usage"]["today"], {"input": 30, "cached": 15, "output": 10, "reasoning": 2, "total": 40})
        self.assertEqual(len(live["tasks"]), 1)
        self.assertEqual(live["tasks"][0]["tokens"]["total"], 530)
        self.assertEqual(Collector(self.home).snapshot()["usage"], live["usage"])

    def test_user_fork_without_subagent_ordinal(self):
        self.modern("original", 30)
        child = str(uuid.uuid4())
        path = self.file(child)
        self.meta(path, child, forked_from_id=self.tid, timestamp=self.now.isoformat())
        self.event("task_started", path, turn_id="copied-turn", started_at=999)
        self.event("token_count", path, info={"total_token_usage": self.usage(30), "last_token_usage": self.usage(30)})
        self.event("thread_settings_applied", path, thread_id=child)
        self.event("task_started", path, turn_id=self.turn)
        self.modern("actual-new", 10, path, child)
        self.assertEqual(self.c.snapshot()["usage"]["today"]["total"], 50)

    def test_legacy_reset_and_migration(self):
        self.legacy(10, 10)
        self.legacy(10, 10)
        self.legacy(30, 20)
        self.legacy(5, 5)  # compacted cumulative counter resets
        self.assertEqual(self.c.snapshot()["usage"]["today"]["total"], 45)
        self.turn = "new"
        self.event("task_started", turn_id=self.turn)
        self.legacy(25, 20)  # context snapshot before first modern record
        self.modern(n=40)
        self.legacy(5, 5)
        self.assertEqual(self.c.snapshot()["usage"]["today"]["total"], 90)

    def test_async_acceptance_partial_answers_retry_and_no_data_leak(self):
        self.item("function_call", call_id="c1", name="request_user_input_async",
                  arguments=json.dumps({"questions": [{"title": "SECRET1"}, {"title": "SECRET2"}]}))
        self.item("function_call_output", call_id="c1", output='{"accepted":true}')
        self.event("task_complete", turn_id=self.turn)
        before = self.c.snapshot()["tasks"][0]
        self.assertEqual(before["status"], "waiting")
        self.assertEqual(before["requestId"], Collector(self.home).snapshot()["tasks"][0]["requestId"])
        self.assertNotIn("SECRET", json.dumps(before))
        for idx in [0, 1]:
            body = json.dumps([{"questionItemId": json.dumps(["request_user_input_async", "c1", idx])}])
            self.item("message", role="user", content=[{"text": "<send_user_message_question_reply>" + body + "</send_user_message_question_reply>"}])
            after = self.c.snapshot()["tasks"][0]
            self.assertEqual(after["status"], "waiting" if idx == 0 else "completed")
        self.assertIsNone(after["requestId"])

    def test_sync_pending_partial_write_and_replacement(self):
        self.item("function_call", call_id="c0", name="request_user_input", arguments="{}")
        self.assertEqual(self.c.snapshot()["tasks"][0]["status"], "waiting")
        payload = json.dumps({"timestamp": self.stamp.isoformat(), "type": "response_item",
                            "payload": {"type": "function_call_output", "call_id": "c0", "output": "{}"}})
        with self.path.open("a") as f:
            f.write(payload[:20])
        self.assertEqual(self.c.snapshot()["tasks"][0]["status"], "waiting")
        with self.path.open("a") as f:
            f.write(payload[20:] + "\n")
        self.assertEqual(self.c.snapshot()["tasks"][0]["status"], "running")
        self.modern()
        self.assertEqual(self.c.snapshot()["usage"]["today"]["total"], 25)
        previous = self.path.with_suffix(".old")
        os.replace(self.path, previous)
        self.meta(self.path, self.tid)
        self.event("task_started", turn_id=self.turn)
        self.modern("replacement", 3)
        self.event("turn_aborted", turn_id=self.turn)
        state = self.c.snapshot()
        self.assertEqual(state["usage"]["today"]["total"], 8)
        self.assertEqual(state["tasks"][0]["status"], "stopped")

    def test_actual_hook_tied_to_open_call(self):
        from types import SimpleNamespace
        observed = []
        def lookup(tid, turn, calls, transcript=None):
            observed.append((tid, turn, set(calls)))
            return {"id": "opaque", "timestamp": self.now.timestamp()} if "outer" in calls else None
        with patch.dict("sys.modules", attention=SimpleNamespace(pending_request=lookup)):
            self.item("custom_tool_call", call_id="outer", name="exec", input="private tool source")
            self.assertEqual(self.c.snapshot()["tasks"][0]["requestId"], "opaque")
            self.item("custom_tool_call_output", call_id="outer", output="private answer")
            self.assertEqual(self.c.snapshot()["tasks"][0]["status"], "running")
        self.assertEqual(observed, [(self.tid, self.turn, {"outer"}), (self.tid, self.turn, set())])

    def make_history(self, status, questions=()):
        with sqlite3.connect(self.home / "thread_history_1.sqlite") as db:
            db.execute("CREATE TABLE thread_turns(thread_id,turn_id,status,rollout_ordinal)")
            db.execute("CREATE TABLE thread_items(thread_id,turn_id,item_id,item_type,item_json,PRIMARY KEY(thread_id,turn_id,item_id))")
            db.execute("INSERT INTO thread_turns VALUES(?,?,?,0)", (self.tid, self.turn, status))
            for cid in questions:
                db.execute("INSERT INTO thread_items VALUES(?,?,?,'agentMessage',?)", (
                    self.tid, self.turn, cid, json.dumps({"questions": [{"title": "local only"}]})))

    def age_file(self):
        t = self.stamp.timestamp()
        os.utime(self.path, (t, t))

    def test_overnight_sync_and_index_read_once(self):
        import collector
        self.stamp = self.now - timedelta(days=4)
        self.item("function_call", name="request_user_input", call_id="call_sync", arguments="{}")
        self.age_file()
        self.make_history("inProgress")
        with patch.object(collector, "history_candidates", wraps=collector.history_candidates) as history:
            first = self.c.snapshot()["tasks"][0]
            self.assertEqual(first["status"], "waiting")
            self.c.discovered = -1  # Force a normal inventory refresh, simulating another poll.
            self.assertEqual(self.c.snapshot()["tasks"][0]["requestId"], first["requestId"])
            self.assertEqual(history.call_count, 1)
        self.stamp = self.now
        self.event("task_started", turn_id="after-interruption")
        self.assertIsNone(self.c.snapshot()["tasks"][0]["requestId"])

    def test_overnight_bound_permission_confirmation(self):
        from types import SimpleNamespace
        self.stamp = self.now - timedelta(days=3)
        self.event("task_started", turn_id=self.turn)
        self.item("custom_tool_call", call_id="outer", name="exec", input="private")
        self.age_file()
        self.make_history("inProgress")
        def observer(tid, turn, calls, transcript=None):
            return {"id": "real-observer", "timestamp": self.stamp.timestamp()} if "outer" in calls else None
        with patch.dict("sys.modules", attention=SimpleNamespace(pending_request=observer)):
            self.assertEqual(self.c.snapshot()["tasks"][0]["requestId"], "real-observer")
            self.item("custom_tool_call_output", call_id="outer", output="done")
            self.age_file()
            self.assertEqual(self.c.snapshot()["tasks"], [])

    def test_overnight_optional_card_until_next_authored_turn(self):
        self.stamp = self.now - timedelta(days=5)
        self.item("function_call", name="request_user_input_async", call_id="call_later", arguments="{}")
        self.item("function_call_output", call_id="call_later", output='{"accepted":true}')
        self.event("task_complete", turn_id=self.turn)
        self.age_file()
        self.make_history("completed", ["call_later"])
        self.assertEqual(Collector(self.home).snapshot()["tasks"][0]["status"], "waiting")
        self.event("task_started", turn_id="another", turn_attribution={"turn_trigger": "composer"})
        self.item("message", role="user", content=[{"text": "<environment_context>...</environment_context>"}])
        self.assertEqual(self.c.snapshot()["tasks"][0]["status"], "waiting")
        self.item("message", role="user", content=[{"text": "继续别的工作"}])
        self.event("task_complete", turn_id="another")
        self.age_file()
        self.assertEqual(Collector(self.home).snapshot()["tasks"], [])

    def test_multiple_waiting_children_independently_clear(self):
        children = []
        for _ in range(2):
            child = str(uuid.uuid4())
            path = self.file(child)
            self.meta(path, child, thread_source="subagent", parent_thread_id=self.tid,
                      subagent_history_start_ordinal=1)
            self.event("task_started", path, turn_id=child)
            self.write("response_item", {"type": "function_call", "name": "request_user_input", "call_id": "call_wait"}, path)
            children.append((child, path))
        waiting = [r for r in self.c.snapshot()["tasks"] if r["status"] == "waiting"]
        self.assertEqual({r["id"] for r in waiting}, {c for c, p in children})
        self.assertEqual({r["openThreadId"] for r in waiting}, {self.tid})
        self.assertEqual(len({r["requestId"] for r in waiting}), 2)
        self.write("response_item", {"type": "function_call_output", "call_id": "call_wait", "output": "{}"}, children[0][1])
        self.assertEqual([r["id"] for r in self.c.snapshot()["tasks"] if r["status"] == "waiting"], [children[1][0]])

    def test_db_name_and_resumed_session(self):
        old_path = self.home / "sessions/2023/01/03" / self.path.name
        old_path.parent.mkdir(parents=True)
        self.path.rename(old_path)
        with sqlite3.connect(self.home / "state_5.sqlite") as db:
            db.execute("CREATE TABLE threads(id,rollout_path,name,first_user_message,title,archived)")
            db.execute("INSERT INTO threads VALUES(?,?,?,?,?,0)", (self.tid, str(old_path), "任务名", "private", "private"))
        self.assertEqual(self.c.snapshot()["tasks"][0]["name"], "任务名")
        with sqlite3.connect(self.home / "state_5.sqlite") as db:
            db.execute("UPDATE threads SET name=first_user_message")
        self.assertIsNone(Collector(self.home).snapshot()["tasks"][0]["name"])


if __name__ == "__main__":
    unittest.main()
