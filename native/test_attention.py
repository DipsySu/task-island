import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import time
import unittest
import uuid

from attention import configure, fingerprint, observe, pending_request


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

    def test_parallel_retries_distinct_requests_and_completed_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp)
            thread, turn = str(uuid.uuid4()), str(uuid.uuid4())
            event = dict(hook_event_name="PermissionRequest", session_id=thread, turn_id=turn,
                         tool_use_id="first")
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(lambda _: observe(event, app), range(24)))
            folder = app / "attention" / thread
            first = pending_request(thread, turn, {"first"}, app)
            self.assertEqual(len(list(folder.glob("*.json"))), 1)
            observe(dict(event, tool_use_id="second"), app)
            both = pending_request(thread, turn, {"first", "second"}, app)
            self.assertNotEqual(first["id"], both["id"])
            self.assertEqual(first, pending_request(thread, turn, {"first"}, app))
            observe(event, app)
            self.assertIsNone(pending_request(thread, turn, set(), app))

    def test_early_inner_hook_uses_outer_exec_and_ignores_background(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp)
            thread, turn = str(uuid.uuid4()), str(uuid.uuid4())
            path = app / f"rollout-{thread}.jsonl"
            event = dict(hook_event_name="PermissionRequest", session_id=thread, turn_id=turn,
                         tool_use_id="inner", tool_name="Bash", transcript_path=str(path))
            def call(name, cid):
                return json.dumps(dict(type="response_item", payload=dict(
                    type="custom_tool_call", name=name, call_id=cid))) + "\n"
            observe(event, app)
            early = pending_request(thread, turn, set(), app, path)
            path.write_text(call("read", "background") + call("functions.exec", "outer"))
            self.assertEqual(early, pending_request(thread, turn, {"outer", "background"}, app, path))
            self.assertIsNone(pending_request(thread, turn, {"background"}, app, path))
            observe(event, app)
            self.assertIsNone(pending_request(thread, turn, {"background"}, app, path))

    def test_no_id_matches_arguments_and_requires_evidence_for_late_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp)
            thread, turn = str(uuid.uuid4()), str(uuid.uuid4())
            path = app / f"rollout-{thread}.jsonl"
            def emit(payload):
                with path.open("a") as f:
                    f.write(json.dumps(dict(type="response_item", payload=payload)) + "\n")
            def call(cid, command):
                emit(dict(type="function_call", name="functions.exec_command", call_id=cid,
                          arguments=json.dumps({"cmd": command})))
            event = dict(hook_event_name="PermissionRequest", session_id=thread, turn_id=turn,
                         tool_name="Bash", tool_input={"command":"review"}, transcript_path=str(path))
            call("review-call", "review")
            call("parallel", "other")
            observe(event, app)
            first = pending_request(thread, turn, {"review-call", "parallel"}, app, path)
            self.assertTrue(first)
            self.assertIsNone(pending_request(thread, turn, {"parallel"}, app, path))
            emit(dict(type="function_call_output", call_id="review-call"))
            observe(event, app)
            self.assertIsNone(pending_request(thread, turn, {"parallel"}, app, path))
            emit(dict(type="function_call_output", call_id="parallel"))
            self.assertIsNone(pending_request(thread, turn, set(), app, path))
            call("new-call", "review")
            observe(event, app)
            self.assertNotEqual(pending_request(thread, turn, {"new-call"}, app, path)["id"], first["id"])

    def test_indistinguishable_parallel_calls_do_not_extend_wait_on_either_survivor(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp)
            thread, turn = str(uuid.uuid4()), str(uuid.uuid4())
            path = app / f"rollout-{thread}.jsonl"
            path.write_text("".join(json.dumps(dict(type="response_item", payload=dict(
                type="custom_tool_call", name="functions.exec", call_id=cid))) + "\n"
                for cid in ("left", "right")))
            observe(dict(hook_event_name="PermissionRequest", session_id=thread,
                         turn_id=turn, transcript_path=str(path)), app)
            self.assertTrue(pending_request(thread, turn, {"left", "right"}, app, path))
            for survivor in ("left", "right"):
                self.assertIsNone(pending_request(thread, turn, {survivor}, app, path))

    def test_legacy_notice_survives_upgrade_and_malformed_neighbors(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp)
            thread, turn = str(uuid.uuid4()), str(uuid.uuid4())
            folder = app / "attention" / thread
            folder.mkdir(parents=True)
            legacy = dict(turn=turn, at=time.time(), id="previous", calls=[fingerprint("known-call")])
            (folder / "old.json").write_text(json.dumps(legacy))
            for i, invalid in enumerate(({"calls": [{}]}, {"at": float("nan")}, {"target": []})):
                (folder / f"invalid-{i}.json").write_text(json.dumps(dict(legacy, **invalid)))
            observe(dict(hook_event_name="PermissionRequest", session_id=thread, turn_id=turn,
                         tool_use_id="known-call"), app)
            self.assertEqual(pending_request(thread, turn, {"known-call"}, app)["id"], "permission-previous")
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
