"""Observe Codex PermissionRequest, leaving the approval decision to its owner."""

import contextlib
import fcntl
import hashlib
import json
import math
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


def tool_tag(name):
    if not isinstance(name, str) or not name:
        return None
    short = name.rsplit(".", 1)[-1].lower()
    if short in {"bash", "shell", "local_shell_call", "shell_command", "exec_command"}:
        short = "shell"
    return fingerprint(short)


def tool_argument(value):
    # Compare only in memory. Hook tool_input can wrap the same shell command
    # in a different schema from the corresponding Responses tool call.
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return "text", value
    if isinstance(value, dict):
        for key in ("cmd", "command"):
            if key in value:
                return "command", value[key]
        if "input" in value:
            return "text", value["input"]
        if value:
            return "object", value
    if isinstance(value, str):
        return "text", value
    return None


def outstanding_calls(transcript, thread, turn):
    if not isinstance(transcript, (str, Path)):
        return {}
    path = Path(transcript)
    if path.suffix != ".jsonl" or not path.stem.endswith(thread):
        return {}
    calls = {}
    current_turn = None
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
                if not isinstance(event, dict) or not isinstance(event.get("payload"), dict):
                    continue
                payload = event["payload"]
                kind = payload.get("type")
                if event.get("type") == "event_msg" and kind == "task_started":
                    calls.clear()
                    current_turn = payload.get("turn_id")
                if event.get("type") != "response_item":
                    continue
                call = payload.get("call_id")
                if not isinstance(call, str):
                    continue
                if kind in CALL_TYPES:
                    name = payload.get("name") or ("local_shell_call" if kind == "local_shell_call" else None)
                    argument = payload.get("arguments", payload.get("input", payload.get("action")))
                    calls[call] = (tool_tag(name), argument)
                elif kind in OUTPUT_TYPES:
                    calls.pop(call, None)
    except OSError:
        return {}
    return calls if current_turn in (None, turn) else {}


def candidates(calls, tag, argument=None, target=None):
    # JS code mode records an outer "exec" instead of its inner tool name.
    if target and any(fingerprint(key) == target for key in calls):
        return [target]
    choices = calls
    if tag:
        named = {key: pair for key, pair in calls.items() if pair[0] == tag}
        choices = named or {key: pair for key, pair in calls.items() if pair[0] in (None, tool_tag("exec"))}
    if argument is not None:
        wanted = tool_argument(argument)
        if wanted is not None:
            inputs = {key: tool_argument(pair[1]) for key, pair in choices.items()}
            exact = [key for key, value in inputs.items() if value == wanted]
            if exact:
                return sorted(fingerprint(key) for key in exact)
            # Distinct native shell commands disprove a match. Keep opaque
            # wrappers as candidates because they may contain the inner tool.
            if wanted[0] == "command":
                choices = {key: pair for key, pair in choices.items()
                           if not inputs[key] or inputs[key][0] != "command"}
    if target:
        # Some hook IDs refer to an inner tool that never appears in the
        # rollout. Only an exact argument match or an outer wrapper can stand in.
        choices = {key: pair for key, pair in choices.items() if pair[0] == tool_tag("exec")}
    return sorted(fingerprint(key) for key in choices)


@contextlib.contextmanager
def notice_lock(folder):
    # The hook is a process per delivery; the reader may bind an early
    # delivery concurrently. Preserve both the original ID and arrival time.
    with (folder / ".lock").open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def notices(folder, turn):
    for path in folder.glob("*.json"):
        try:
            record = json.loads(path.read_bytes())
            if (record.get("turn") == turn and type(record.get("at")) in (int, float)
                    and math.isfinite(record["at"]) and isinstance(record.get("id"), str)
                    and all(isinstance(record.get(key, []), list)
                            and all(isinstance(item, str) for item in record.get(key, []))
                            for key in ("calls", "skip")) and "calls" in record
                    and all(record.get(key) is None or isinstance(record[key], str) for key in ("tool", "target"))):
                yield path, record
        except (OSError, ValueError, AttributeError, OverflowError):
            continue


def observe(event, app_dir=None):
    if event.get("hook_event_name") != "PermissionRequest":
        return
    thread, turn = canonical_id(event.get("session_id")), canonical_id(event.get("turn_id"))
    if not thread or not turn:
        return
    item = event.get("tool_use_id")
    target = fingerprint(item) if isinstance(item, str) and item else None
    tag = tool_tag(event.get("tool_name"))
    calls = outstanding_calls(event.get("transcript_path"), thread, turn)
    bound = candidates(calls, tag, event.get("tool_input"), target)
    needs_new_call = False
    folder = (app_dir or APP_DIR) / "attention" / thread
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    now = time.time()
    with notice_lock(folder):
        for path, record in notices(folder, turn):
            old = record["calls"]
            if target:
                # Older versions stored only the hashed outer call.
                if record.get("target") == target or ("target" not in record and old == [target]):
                    if not old and bound:
                        record["calls"] = bound
                        write_json(path, record)
                    return
            elif record.get("target") is None and record.get("tool", tag) == tag:
                if old and bound and set(bound).issubset(old):
                    return
                if old and not bound:
                    # A retry may arrive after the tool finished. A second,
                    # unidentified early hook needs a fresh call to corroborate it.
                    needs_new_call = True
                if not old and now - record["at"] <= 30:
                    if bound:
                        record["calls"] = bound
                        write_json(path, record)
                    return
        request = uuid.uuid4().hex
        notice = {"id": request, "turn": turn, "at": now, "calls": bound, "target": target, "tool": tag}
        if not bound and calls:
            notice["skip"] = sorted(fingerprint(key) for key in calls)
        if needs_new_call:
            notice["needsNewCall"] = True
        write_json(folder / (request + ".json"), notice)
        for path in folder.glob("*.json"):
            with contextlib.suppress(OSError):
                if path.stat().st_mtime < now - 86400 * 7:
                    path.unlink()


def pending_request(thread_id, turn_id, active_call_ids, app_dir=None, transcript=None):
    thread, turn = canonical_id(thread_id), canonical_id(turn_id)
    if not thread or not turn:
        return None
    folder = (app_dir or APP_DIR) / "attention" / thread
    if not folder.is_dir():
        return None
    active = {fingerprint(item) for item in active_call_ids if isinstance(item, str)}
    now = time.time()
    matches = []
    scanned = None
    with notice_lock(folder):
        for path, record in notices(folder, turn):
            stamped = record["at"]
            if stamped > now + 5:
                continue
            target = record.get("target")
            bound = set(record["calls"])
            if target in active and bound != {target}:
                bound = {target}
                record["calls"] = [target]
                write_json(path, record)
            if bound:
                # If two calls are indistinguishable, waiting is certain only
                # while every candidate is still outstanding.
                if not bound.issubset(active):
                    continue
            else:
                if now - stamped > 30:
                    continue
                if active and transcript is not None:
                    if scanned is None:
                        scanned = {key: value for key, value in outstanding_calls(transcript, thread, turn).items()
                                   if fingerprint(key) in active}
                    bound = set(candidates(scanned, record.get("tool"), target=target)) - set(record.get("skip", []))
                elif target is None:
                    bound = active
                if bound:
                    record["calls"] = sorted(bound)
                    write_json(path, record)
                elif record.get("needsNewCall"):
                    continue
            matches.append((stamped, record["id"]))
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
