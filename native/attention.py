"""Observe Codex PermissionRequest, leaving the approval decision to its owner."""

import contextlib
import hashlib
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import time
import uuid

APP_DIR = Path.home() / "Library/Application Support/TaskIsland"
CALL_TYPES = {"function_call", "custom_tool_call", "local_shell_call"}
OUTPUT_TYPES = {"function_call_output", "custom_tool_call_output", "local_shell_call_output"}
MAX_TAIL = 1024 * 1024


def canonical_id(value):
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        return None
    return str(parsed)


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()[:32]


def write_json(path, value, mode=0o600):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), mode)
            json.dump(value, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def outstanding_calls(transcript, thread):
    """Bind an approval to the outer Responses call, even in JS code mode."""
    if not isinstance(transcript, str):
        return []
    path = Path(transcript)
    if path.suffix != ".jsonl" or not path.stem.endswith(thread):
        return []
    calls = {}
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, os.SEEK_END)
            start = max(0, size - MAX_TAIL)
            stream.seek(start)
            if start:
                stream.readline(MAX_TAIL)
            for raw in stream:
                if not raw.endswith(b"\n"):
                    break
                try:
                    event = json.loads(raw)
                except (ValueError, UnicodeError):
                    continue
                payload = event.get("payload") or {}
                kind = payload.get("type")
                if event.get("type") == "event_msg" and kind == "task_started":
                    calls.clear()
                if event.get("type") != "response_item":
                    continue
                call = payload.get("call_id")
                if not isinstance(call, str):
                    continue
                if kind in CALL_TYPES:
                    calls[call] = None
                elif kind in OUTPUT_TYPES:
                    calls.pop(call, None)
    except OSError:
        return []
    return list(calls)


def observe(event, app_dir=None):
    if event.get("hook_event_name") != "PermissionRequest":
        return
    thread = canonical_id(event.get("session_id"))
    turn = canonical_id(event.get("turn_id"))
    if not thread or not turn:
        return
    item = event.get("tool_use_id")
    calls = outstanding_calls(event.get("transcript_path"), thread)
    if isinstance(item, str) and item in calls:
        calls = [item]
    elif not calls and isinstance(item, str) and item:
        calls = [item]
    # The official PermissionRequest payload has no guaranteed tool_use_id.
    # Preserve only hashed outer call IDs, thread/turn IDs and the arrival time.
    folder = (app_dir or APP_DIR) / "attention" / thread
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    request = uuid.uuid4().hex
    notice = {"id": request, "turn": turn, "at": time.time(),
              "calls": [fingerprint(call) for call in calls]}
    write_json(folder / (request + ".json"), notice)
    for path in folder.glob("*.json"):
        with contextlib.suppress(OSError):
            if path.stat().st_mtime < notice["at"] - 86400 * 7:
                path.unlink()


def pending_request(thread_id, turn_id, active_call_ids, app_dir=None):
    thread, turn = canonical_id(thread_id), canonical_id(turn_id)
    if not thread or not turn:
        return None
    folder = (app_dir or APP_DIR) / "attention" / thread
    if not folder.is_dir():
        return None
    active = {fingerprint(item) for item in active_call_ids if isinstance(item, str)}
    now = time.time()
    matches = []
    for path in folder.glob("*.json"):
        try:
            record = json.loads(path.read_bytes())
            stamped = float(record["at"])
            if record["turn"] != turn or stamped > now + 5:
                continue
            bound = set(record["calls"])
            if not bound:
                # An early hook can precede the transcript flush. The next
                # poll can bind the actual call without storing its contents.
                if now - stamped > 30:
                    continue
                if active:
                    record["calls"] = sorted(active)
                    write_json(path, record)
            elif bound.isdisjoint(active):
                continue
            matches.append((stamped, record["id"]))
        except (OSError, KeyError, ValueError, TypeError):
            continue
    if not matches:
        return None
    stamped, request = max(matches)
    return {"id": "permission-" + request, "timestamp": stamped, "activity": "等待操作确认"}


def configure(install, home=None):
    codex_home = home or Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    path = codex_home / "hooks.json"
    script = Path(__file__).resolve()
    command = " ".join(shlex.quote(str(x)) for x in (sys.executable, script, "hook"))
    group = {"hooks": [{"type": "command", "command": command, "timeout": 3,
                        "statusMessage": "任务岛 · 确认提醒"}]}
    if not path.exists() and not install:
        return False
    original = path.read_bytes() if path.exists() else None
    config = json.loads(original) if original is not None else {}
    hooks = config.setdefault("hooks", {})
    entries = hooks.get("PermissionRequest", [])
    if not isinstance(entries, list):
        raise ValueError("Invalid Codex PermissionRequest configuration")
    if install:
        if group in entries:
            return False
        hooks["PermissionRequest"] = entries + [group]
    else:
        kept = [entry for entry in entries if entry != group]
        if kept == entries:
            return False
        if kept:
            hooks["PermissionRequest"] = kept
        else:
            hooks.pop("PermissionRequest")
    if (path.read_bytes() if path.exists() else None) != original:
        raise RuntimeError("Hook configuration changed; retry the operation")
    codex_home.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_json(path, config, path.stat().st_mode & 0o777 if path.exists() else 0o600)
    return True


if __name__ == "__main__":
    if sys.argv[1:] == ["hook"]:
        # No stdout, no approval decision, and an unavailable island must
        # never delay or fail the normal Codex confirmation dialog.
        try:
            data = sys.stdin.buffer.read(4 * 1024 * 1024 + 1)
            if len(data) <= 4 * 1024 * 1024:
                observe(json.loads(data))
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    elif sys.argv[1:] in (["install"], ["uninstall"]):
        print("updated" if configure(sys.argv[1] == "install") else "unchanged")
    else:
        sys.exit("usage: attention.py {hook|install|uninstall}")
