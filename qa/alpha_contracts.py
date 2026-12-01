"""Mac mini alpha acceptance cases. Run with python3 qa/alpha_contracts.py -v."""
import json
from datetime import datetime, timezone
from pathlib import Path
import sys
import tempfile
import unittest
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native"))
from attention import observe, pending_request
from claude_source import ClaudeSource
from collector import Collector


def append(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row) + "\n")


class AlphaContracts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.thread = str(uuid4())
        self.turn = str(uuid4())
        self.transcript = self.root / "sessions" / ("rollout-" + self.thread + ".jsonl")
        self.stamp = datetime.now(timezone.utc).isoformat()
        self.notice = dict(hook_event_name="PermissionRequest", session_id=self.thread,
                           turn_id=self.turn, transcript_path=str(self.transcript))

    def pending(self, calls):
        return pending_request(self.thread, self.turn, calls, self.root)

    def test_retried_permission_hook_keeps_one_notification_id(self):
        event = dict(self.notice, tool_use_id="approval")
        observe(event, self.root)
        first = self.pending(["approval"])
        self.assertIsNotNone(first)
        observe(event, self.root)
        self.assertEqual(self.pending(["approval"])["id"], first["id"])

    def test_background_tool_does_not_keep_a_resolved_request_waiting(self):
        for call_id, tool in [("approval", "exec"), ("background", "read")]:
            append(self.transcript, dict(type="response_item",
                   payload=dict(type="custom_tool_call", name=tool, call_id=call_id)))
        observe(dict(self.notice, tool_name="exec"), self.root)
        self.assertIsNotNone(self.pending(["approval", "background"]))
        append(self.transcript, dict(type="response_item",
               payload=dict(type="custom_tool_call_output", call_id="approval", output="done")))
        self.assertIsNone(self.pending(["background"]))

    def test_claude_revised_measurement_returns_consistent_components(self):
        path = self.root / "projects" / "example" / (self.thread + ".jsonl")
        for tokens_in, tokens_out in [(100, 10), (90, 25), (90, 25)]:
            append(path, dict(type="assistant", timestamp=self.stamp, sessionId=self.thread,
                   message=dict(id="same-response", model="claude-fixture",
                                usage=dict(input_tokens=tokens_in, output_tokens=tokens_out))))
        periods = ClaudeSource(self.root).snapshot()["periods"]
        reported = {key: (row["input"], row["output"], row["total"]) for key, row in periods.items()}
        self.assertEqual(reported, dict.fromkeys(("day", "week", "month", "all"), (90, 25, 115)))

    def test_codex_fills_in_a_previously_unmeasured_response(self):
        collector = Collector(self.root, self.root / "cache")

        def record(usage):
            append(self.transcript, dict(type="token_usage_record", timestamp=self.stamp,
                   payload=dict(thread_id=self.thread, turn_id=self.turn,
                                response_id="same-response", usage=usage)))
            snapshot = collector.snapshot()
            if collector.history.worker:
                collector.history.worker.join(timeout=5)
                self.assertFalse(collector.history.worker.is_alive())
                snapshot = collector.snapshot()
            return snapshot["usage"]

        initial = record({})
        sample = dict(input_tokens=30, output_tokens=11, total_tokens=41)
        corrected = record(sample)
        replay = record(sample)
        with self.subTest("unknown measurement"):
            self.assertIn("day", initial["partialPeriods"])
        with self.subTest("completed measurement"):
            windows = ("day", "week", "month", "all")
            for snapshot in (corrected, replay):
                self.assertEqual([snapshot["periods"][w]["total"] for w in windows], [41] * len(windows))


if __name__ == "__main__":
    unittest.main()
