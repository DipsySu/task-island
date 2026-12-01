import json
from pathlib import Path
import tempfile
import unittest
import uuid

from attention import configure, observe, pending_request


class PermissionObserverTests(unittest.TestCase):
    def test_codex_call_and_output_correlate_without_retaining_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp)
            thread, turn = str(uuid.uuid4()), str(uuid.uuid4())
            transcript = app / f"rollout-{thread}.jsonl"
            call = {"type": "response_item", "payload": {
                "type": "custom_tool_call", "call_id": "outer-call", "input": "private command"}}
            transcript.write_text(json.dumps(call) + "\n")
            event = {"hook_event_name": "PermissionRequest", "session_id": thread,
                     "turn_id": turn, "tool_name": "Bash", "transcript_path": str(transcript),
                     "tool_input": {"description": "private reason"}}
            observe(event, app)
            request = pending_request(thread, turn, {"outer-call"}, app)
            self.assertEqual(request["activity"], "等待操作确认")
            self.assertEqual(request, pending_request(thread, turn, {"outer-call"}, app))
            self.assertIsNone(pending_request(thread, turn, set(), app))
            self.assertIsNone(pending_request(thread, str(uuid.uuid4()), {"outer-call"}, app))
            stored = next((app / "attention" / thread).glob("*.json")).read_text()
            for value in ("outer-call", "private command", "private reason", str(transcript)):
                self.assertNotIn(value, stored)

    def test_early_hook_binds_when_rollout_is_flushed(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp)
            thread, turn = str(uuid.uuid4()), str(uuid.uuid4())
            observe({"hook_event_name": "PermissionRequest", "session_id": thread,
                     "turn_id": turn}, app)
            self.assertTrue(pending_request(thread, turn, set(), app))
            self.assertTrue(pending_request(thread, turn, {"outer-call"}, app))
            self.assertIsNone(pending_request(thread, turn, set(), app))

    def test_registration_and_removal_preserve_other_hooks(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            original = {"versionInfo": "keep", "hooks": {"PermissionRequest": [
                {"matcher": "Write", "hooks": [{"type": "command", "command": "elsewhere"}]}]}}
            path = home / "hooks.json"
            path.write_text(json.dumps(original))
            self.assertTrue(configure(True, home))
            self.assertFalse(configure(True, home))
            self.assertTrue(configure(False, home))
            self.assertEqual(json.loads(path.read_text()), original)
            self.assertFalse(configure(False, home))


if __name__ == "__main__":
    unittest.main()
