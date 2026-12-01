import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from claude_source import ClaudeSource, normalized_usage


class ClaudeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.tid = str(uuid4())
        self.ts = datetime.now(timezone.utc).isoformat()
        self.path = self.home / "projects" / "workspace" / (self.tid + ".jsonl")
        self.path.parent.mkdir(parents=True)
        self.registry = self.home / "sessions" / (str(os.getpid()) + ".json")
        self.registry.parent.mkdir()
        self.s = ClaudeSource(self.home)

    def append(self, row, path=None):
        path = path or self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            f.write(json.dumps({"sessionId": self.tid, "timestamp": self.ts,
                                "cwd": "/Users/test/workspace", **row}) + "\n")

    def response(self, mid="msg_1", **changes):
        return {"type": "assistant", "requestId": "req_" + mid, "message": {
            "id": mid, "model": "claude-test", "usage": {"input_tokens": 3,
            "cache_read_input_tokens": 10, "cache_creation_input_tokens": 7,
            "output_tokens": 6, "output_tokens_details": {"thinking_tokens": 4}},
            "content": [{"type": "text", "text": "PRIVATE ANSWER"}], "stop_reason": "end_turn", **changes}}

    def register(self, status, since, **kw):
        self.registry.write_text(json.dumps({"sessionId": self.tid, "pid": os.getpid(),
            "cwd": "/Users/test/workspace", "nameSource": "user", "name": "A test",
            "status": status, "statusUpdatedAt": since, **kw}))

    def test_cache_writes_reads_reasoning_billing(self):
        self.append(self.response())
        self.append(self.response())
        self.append(self.response(), self.path.parent / self.tid / "subagents" / "agent-abc.jsonl")
        z = self.s.snapshot()
        self.assertEqual(z["today"], dict(input=20, output=6, total=26, cached=10, cacheWrite=7, reasoning=4))
        self.assertEqual(z["tasks"][0]["tokens"], z["today"])
        self.assertNotIn("PRIVATE", json.dumps(z))
        self.assertEqual(self.s.snapshot(), z)

    def test_terminal_correction_survives_older_stream_replays_and_fork_removal(self):
        streamed = self.response(usage={"input_tokens": 100, "output_tokens": 10}, stop_reason=None)
        final = self.response(usage={"input_tokens": 70, "output_tokens": 26}, stop_reason="end_turn")
        self.append(streamed)
        self.assertEqual(self.s.snapshot()["today"]["total"], 110)
        self.append(final)
        fork = self.path.parent / self.tid / "subagents" / "agent-copy.jsonl"
        self.append(streamed, fork)
        self.s.discovered = 0
        self.append(streamed)
        expected = dict(input=70, output=26, total=96, cached=None, cacheWrite=None, reasoning=None)
        for snapshot in (self.s.snapshot(), ClaudeSource(self.home).snapshot()):
            self.assertEqual(snapshot["tasks"][0]["tokens"], expected)
            self.assertTrue(all(r == expected for r in snapshot["periods"].values()))
        fork.unlink()
        self.s.discovered = 0
        self.assertEqual(self.s.snapshot()["today"], expected)

    def test_only_matching_details_enrich_a_measured_snapshot(self):
        usage = {"input_tokens": 50, "output_tokens": 7}
        self.append(self.response(usage=usage))
        self.append(self.response(usage={"output_tokens": 7, "output_tokens_details": {"thinking_tokens": 3}}))
        # This is the same inclusive input, but a different uncached input measurement.
        self.append(self.response(usage={"input_tokens": 40, "cache_read_input_tokens": 10, "output_tokens": 1},
                                  stop_reason=None))
        self.append(self.response(usage={"input_tokens": 50, "cache_creation_input_tokens": 0}))
        expected = dict(input=50, output=7, total=57, cached=None, cacheWrite=0, reasoning=3)
        self.assertEqual(self.s.snapshot()["today"], expected)
        self.assertIsNone(normalized_usage({"output_tokens": 2, "output_tokens_details": {"thinking_tokens": 3}})["reasoning"])

    def test_older_terminal_copy_cannot_overwrite_a_later_terminal_revision(self):
        start = datetime.now(timezone.utc).replace(microsecond=0)
        older = datetime.fromtimestamp(start.timestamp() - 10, timezone.utc).isoformat()
        fork = self.path.parent / self.tid / "subagents" / "agent-copy.jsonl"
        for path, stamp, amount in [(self.path, start.isoformat(), 7), (fork, older, 9)]:
            self.append(dict(self.response(usage={"input_tokens": amount, "output_tokens": 1}),
                             timestamp=stamp), path)
        self.assertEqual(self.s.snapshot()["periods"]["all"]["total"], 8)
        self.path.unlink()
        self.s.discovered = 0
        self.assertEqual(self.s.snapshot()["periods"]["all"]["total"], 10)

    def test_independent_subagent_owns_usage_without_extra_task(self):
        self.append(self.response())
        self.append(self.response("msg_2"), self.path.parent / self.tid / "subagents" / "agent-abc.jsonl")
        s = self.s.snapshot()
        self.assertEqual(s["today"]["total"], 52)
        self.assertEqual(len(s["tasks"]), 1)
        self.assertEqual(s["tasks"][0]["tokens"]["total"], 52)

    def test_native_waiting_repeats_and_resolution(self):
        self.register("waiting", self.ts, waitingFor="permission prompt")
        t = self.s.snapshot()["tasks"][0]
        self.assertEqual((t["status"], t["activity"]), ("waiting", "需要你确认"))
        self.assertIsNone(t["tokens"])
        self.assertEqual(self.s.snapshot()["tasks"][0]["requestId"], t["requestId"])
        self.register("waiting", self.ts, waitingFor="input needed")
        q = self.s.snapshot()["tasks"][0]
        self.assertEqual(q["activity"], "需要你回答")
        self.assertNotEqual(t["requestId"], q["requestId"])
        self.register("idle", self.ts)
        z = self.s.snapshot()["tasks"][0]
        self.assertEqual(z["status"], "completed")
        self.assertIsNone(z["requestId"])

    def test_only_native_waiting_or_live_background_blocked_is_confirmation(self):
        self.append(self.response(content=[{"type": "tool_use", "name": "Write", "input": {"body": "PRIVATE"}}],
                                  stop_reason="tool_use"))
        self.assertEqual(self.s.snapshot()["tasks"][0]["status"], "running")
        self.registry.write_text(json.dumps({"pid": os.getpid()+1, "sessionId": self.tid, "status":"waiting"}))
        self.assertIsNone(self.s.snapshot()["tasks"][0]["requestId"])

    def test_legacy_unknown_breakdown_and_synthetic(self):
        self.append(self.response(usage={"input_tokens": 2, "output_tokens": 5}))
        self.append(self.response(mid="err", model="<synthetic>"))
        z = self.s.snapshot()
        self.assertEqual(z["today"]["total"], 7)
        self.assertIsNone(z["today"]["reasoning"])
        self.assertIsNone(z["today"]["cached"])
        self.assertIsNone(normalized_usage({"output_tokens": 1})["total"])
        self.append(self.response(mid="omitted", usage=None))
        self.assertIsNone(self.s.snapshot()["today"]["total"])

    def test_interruption_and_native_process_exit_clear_wait(self):
        self.append(self.response(stop_reason="tool_use"))
        self.register("waiting", self.ts, waitingFor="permission prompt")
        self.assertEqual(self.s.snapshot()["tasks"][0]["status"], "waiting")
        self.registry.unlink()
        self.assertEqual(self.s.snapshot()["tasks"][0]["status"], "stopped")
        self.append({"type":"user", "message":{"content":[{"type":"text","text":"[Request interrupted by user]"}]}})
        self.assertEqual(ClaudeSource(self.home).snapshot()["tasks"][0]["status"], "stopped")

    def test_partial_writer_and_rotation(self):
        self.append(self.response())
        self.assertEqual(self.s.snapshot()["today"]["total"], 26)
        r = self.response("next")
        data = json.dumps(dict(sessionId=self.tid, timestamp=self.ts, **r))
        with self.path.open("a") as stream: stream.write(data[:28])
        self.assertEqual(self.s.snapshot()["today"]["total"], 26)
        with self.path.open("a") as stream: stream.write(data[28:] + "\n")
        self.assertEqual(self.s.snapshot()["today"]["total"], 52)
        new = self.path.with_suffix(".part")
        self.append(self.response("restored"), new)
        os.replace(new, self.path)
        self.assertEqual(self.s.snapshot()["today"]["total"], 26)

    def test_excludes_gateway_backend_and_uninstalled(self):
        self.append(dict(self.response(), cwd=f"/private/tmp/magpie-claude-work-{os.getuid()}"))
        z = self.s.snapshot()
        self.assertEqual(z["tasks"], [])
        self.assertEqual(z["today"]["total"], 0)
        self.assertEqual(ClaudeSource(self.home/"absent").snapshot()["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
