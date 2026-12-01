"""Read-only, incremental Codex rollout projection for Task Island (standard library)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import sqlite3
import threading
import time
import unicodedata
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

from periods import period_starts, period_totals, totals

FIELDS = {"input": "input_tokens", "cached": "cached_input_tokens",
          "output": "output_tokens", "reasoning": "reasoning_output_tokens", "total": "total_tokens"}
UUID_SUFFIX = re.compile(r'([0-9a-fA-F-]{36})\.jsonl$')
STALE_RUNNING = 30 * 60
RETAIN = 24 * 3600
HISTORY_VERSION = 4


def zeros():
    return dict.fromkeys(FIELDS, 0)


def counts(raw):
    raw = raw if isinstance(raw, dict) else {}
    result = {key: value if type(value) is int and value >= 0 else 0
              for key, field in FIELDS.items() for value in [raw.get(field)]}
    if "total_tokens" not in raw:
        result["total"] = result["input"] + result["output"]
    return result


def response_counts(raw):
    """A total is known when reported directly or when both its components exist."""
    if not isinstance(raw, dict):
        return None
    def valid(key):
        value = raw.get(key)
        return type(value) is int and value >= 0
    if valid("total_tokens"):
        return counts(raw)
    if valid("input_tokens") and valid("output_tokens"):
        result = counts(raw)
        result["total"] = result["input"] + result["output"]
        return result
    return None


def add(target, delta):
    for key in FIELDS:
        target[key] += delta[key]


def instant(raw):
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except (AttributeError, TypeError, ValueError, OverflowError):
        return 0


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def short_text(value, limit):
    if not isinstance(value, str):
        return ""
    return "".join(c for c in value if not unicodedata.category(c).startswith("C")).strip()[:limit]


def command_label(command, parsed=()):
    # Only a fixed vocabulary leaves the collector. Command strings and arguments stay local.
    try:
        args = shlex.split(command[:2048]) if isinstance(command, str) else []
    except ValueError:
        args = []
    n = Path(args[0]).name if args else ""
    if n in {"pytest", "swift", "cargo", "go", "xcodebuild", "npm", "pnpm", "yarn", "python", "python3"}:
        if n == "pytest" or any(a in {"test", "tests", "pytest", "unittest"} for a in args[1:6]):
            return "正在运行测试"
        if n == "xcodebuild" or "build" in args[1:5]:
            return "正在构建项目"
    if n in {"swiftc", "make", "cmake", "ninja"}:
        return "正在构建项目"
    if n == "git":
        return "正在检查版本库"
    if n in {"rg", "grep", "find", "fd"}:
        return "正在查找代码"
    if n in {"cat", "sed", "head", "tail", "ls"}:
        return "正在查看文件"
    parser_types = {c.get("type") for c in parsed if isinstance(c, dict)}
    if "search" in parser_types:
        return "正在查找代码"
    if parser_types & {"read", "list_files"}:
        return "正在查看文件"
    return "正在运行命令"


def tool_label(name, namespace=""):
    name = name.rsplit(".", 1)[-1]
    if name in {"apply_patch", "write_file", "edit_file"}:
        return "正在编辑文件"
    if name in {"spawn_agent", "followup_task", "send_message", "wait_agent"}:
        return "正在协调子任务"
    if name in {"exec_command", "write_stdin"}:
        return "正在运行命令"
    if name in {"web__run", "search_query", "web_search"} or namespace == "web":
        return "正在查资料"
    if name in {"js", "getScreenshot"} and "cua" in namespace:
        return "正在操作界面"
    if name == "view_image":
        return "正在查看图片"
    if "imagegen" in name:
        return "正在生成图片"
    return "正在使用工具"


def obj(raw):
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def answered_questions(value):
    tag = "<send_user_message_question_reply>"
    if not isinstance(value, str) or not value.startswith(tag):
        return
    try:
        answers = json.loads(value[len(tag):].split("</send_user_message_question_reply>", 1)[0])
        for answer in answers:
            name, cid, index = json.loads(answer["questionItemId"])
            if name == "request_user_input_async" and isinstance(cid, str) and type(index) is int:
                yield cid, index
    except (TypeError, ValueError, KeyError):
        return


def history_candidates(home):
    """Look up only current turns and structured unanswered question cards in Codex's index."""
    candidates = set()
    for path in sorted(home.glob("thread_history_*.sqlite"), reverse=True):
        try:
            db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.25)
            try:
                # A superseded inProgress row from an interrupted older turn is not current.
                candidates.update(row[0] for row in db.execute("""
                    SELECT t.thread_id FROM thread_turns t WHERE t.status='inProgress'
                    AND NOT EXISTS (SELECT 1 FROM thread_turns newer WHERE newer.thread_id=t.thread_id
                    AND newer.rollout_ordinal > t.rollout_ordinal)"""))
                indices = {row[1] for row in db.execute("PRAGMA index_list(thread_items)")}
                # The composite PK lets SQLite filter item IDs in its compact index before reading JSON.
                hint = "INDEXED BY sqlite_autoindex_thread_items_1" if "sqlite_autoindex_thread_items_1" in indices else ""
                questions = defaultdict(dict)
                for tid, cid, size in db.execute(f"""
                    SELECT thread_id, item_id, json_array_length(item_json,'$.questions')
                    FROM thread_items {hint} WHERE item_id GLOB 'call_*' AND item_type='agentMessage'
                    AND json_type(item_json,'$.questions')='array'"""):
                    if size:
                        questions[tid][cid] = set(range(size))
                for tid, requests in questions.items():
                    for (text,) in db.execute("""
                        SELECT json_extract(item_json,'$.content[0].text')
                        FROM thread_items WHERE thread_id=? AND item_type='userMessage'
                        AND instr(item_json,'<send_user_message_question_reply>')>0""", (tid,)):
                        for cid, index in answered_questions(text):
                            if cid in requests:
                                requests[cid].discard(index)
                    if any(requests.values()):
                        candidates.add(tid)
                break
            finally:
                db.close()
        except (sqlite3.Error, OSError):
            continue
    return candidates


class Rollout:
    def __init__(self, tid):
        self.tid = tid
        self.parent = None
        self.inherited = False
        self.own_settings = False
        self.created = 0
        self.hidden = False
        self.project = "Codex"
        self.name = None
        self.archived = False
        self.position = self.ordinal = self.skip = 0
        self.identity = None
        self.observed = None
        self.tail = None
        self.status = None
        self.activity = ""
        self.updated = 0
        self.turn = None
        self.human_turn = False
        self.pending = {}
        self.usage = zeros()
        self.days = defaultdict(zeros)
        # Only surface write tokens when every included increment reports them.
        self.cache_write_days = defaultdict(lambda: [0, 0])
        self.cache_write_all = [0, 0]
        self.seen = set()
        self.unmeasured = {}  # response ID -> first event time, including after a day boundary
        self.baseline = self.baseline_write = None
        self.replayed_baseline = False
        self.provisional_write = defaultdict(lambda: [0, 0])
        self.modern_turns = set()
        self.provisional = defaultdict(zeros)
        self.active_calls = set()

    def update(self, status, label, when):
        self.status, self.activity, self.updated = status, label, when

    def add_usage(self, when, delta):
        add(self.usage, delta)
        add(self.days[datetime.fromtimestamp(when).date()], delta)

    def usage_record(self, payload, when):
        if payload.get("thread_id", self.tid) != self.tid:
            return
        rid = payload.get("response_id") or (payload.get("turn_id"), when)
        if rid in self.seen:
            return
        turn = payload.get("turn_id") or self.turn
        if turn not in self.modern_turns:
            self.modern_turns.add(turn)
            if turn == self.turn:
                # Initial context snapshots can precede the first response of a turn.
                for day, values in self.provisional.items():
                    correction = {k: -v for k, v in values.items()}
                    add(self.usage, correction)
                    add(self.days[day], correction)
                for day, (covered, written) in self.provisional_write.items():
                    for tracker in (self.cache_write_days[day], self.cache_write_all):
                        tracker[0] -= covered
                        tracker[1] -= written
                self.provisional.clear()
                self.provisional_write.clear()
        raw = payload.get("usage")
        delta = response_counts(raw)
        if delta is None:
            self.unmeasured.setdefault(rid, when)
            return
        self.seen.add(rid)
        when = self.unmeasured.pop(rid, when)
        self.add_usage(when, delta)
        write = raw.get("cache_write_input_tokens")
        if type(write) is int and write >= 0:
            day = datetime.fromtimestamp(when).date()
            for coverage in (self.cache_write_days[day], self.cache_write_all):
                coverage[0] += delta["total"]
                coverage[1] += write

    def remember_replayed_usage(self, payload):
        raw = (payload.get("info") or {}).get("total_token_usage")
        if isinstance(raw, dict):
            self.baseline = counts(raw)
            written = raw.get("cache_write_input_tokens")
            self.baseline_write = written if type(written) is int and written >= 0 else None
            self.replayed_baseline = True

    def skip_replay(self, line, ordinal):
        if ordinal >= self.skip:
            return False
        if b'"token_count"' in line[:220] and b'"event_msg"' in line[:220]:
            try:
                self.remember_replayed_usage(json.loads(line)["payload"])
            except (ValueError, TypeError, KeyError, AttributeError):
                pass
        return True

    def legacy_usage(self, payload, when):
        info = payload.get("info") or {}
        if not isinstance(info, dict) or not isinstance(info.get("total_token_usage"), dict):
            return
        cumulative = counts(info["total_token_usage"])
        last = info.get("last_token_usage") or {}
        if self.replayed_baseline and cumulative != self.baseline:
            # Spawned threads sometimes start an independent cumulative counter at response one.
            if isinstance(last, dict) and cumulative == counts(last):
                self.baseline = self.baseline_write = None
            self.replayed_baseline = False
        written = info["total_token_usage"].get("cache_write_input_tokens")
        previous_written = self.baseline_write
        self.baseline_write = written if type(written) is int and written >= 0 else None
        if self.turn in self.modern_turns:
            # token_count's UI totals can RESET on compaction even as thread totals grow.
            self.baseline = cumulative
            return
        if self.baseline == cumulative:
            return  # Companion token_count, repeated UI snapshot or replay.
        write_delta = None
        if self.baseline and all(cumulative[k] >= self.baseline[k] for k in FIELDS):
            delta = {k: cumulative[k] - self.baseline[k] for k in FIELDS}
            if previous_written is not None and self.baseline_write is not None and written >= previous_written:
                write_delta = written - previous_written
        else:
            # A reset or first snapshot must not attribute old lifetime totals to this day.
            delta = counts(last)
        if write_delta is None and isinstance(last, dict) and counts(last) == delta:
            write_delta = last.get("cache_write_input_tokens")
        self.baseline = cumulative
        self.add_usage(when, delta)
        day = datetime.fromtimestamp(when).date()
        add(self.provisional[day], delta)
        if type(write_delta) is int and write_delta >= 0:
            for tracker in (self.cache_write_days[day], self.cache_write_all, self.provisional_write[day]):
                tracker[0] += delta["total"]
                tracker[1] += write_delta

    def user_input(self, chunks, when, human=False):
        if not self.pending:
            return
        texts = [c.get("text") for c in chunks if isinstance(c, dict) and isinstance(c.get("text"), str)]
        explicit = False
        for value in texts:
            if value.startswith("<send_user_message_question_reply>"):
                explicit = True
            for cid, index in answered_questions(value):
                entry = self.pending.get(cid)
                if entry and entry["name"] == "request_user_input_async":
                    entry["questions"].discard(index)
                    if not entry["questions"]:
                        self.pending.pop(cid)
                        self.updated = when
        if explicit or not human or not any(text.strip() and not text.lstrip().startswith("<") for text in texts):
            return
        # The user continued in the composer on a later turn. Optional async cards
        # from an earlier turn no longer establish that the current task needs attention.
        self.pending = {cid: item for cid, item in self.pending.items()
                        if item["name"] != "request_user_input_async" or item["turn"] == self.turn}

    def request(self, call, name, when, questions=1):
        if isinstance(call, str) and call and call not in self.pending:
            self.pending[call] = {"time": when, "turn": self.turn, "name": name, "questions": set(range(max(1, questions)))}
            self.updated = when

    def response_item(self, p, when):
        kind = p.get("type")
        cid = p.get("call_id")
        if kind == "message" and p.get("role") == "user":
            self.user_input(p.get("content") or [], when, self.human_turn)
        elif kind in {"function_call", "custom_tool_call"}:
            if isinstance(cid, str):
                self.active_calls.add(cid)
            name = (p.get("name") or "").rsplit(".", 1)[-1]
            if name in {"request_user_input", "request_user_input_async", "request_permissions"}:
                self.request(cid, name, when, len(obj(p.get("arguments")).get("questions") or []))
            elif self.status == "running":
                label = tool_label(name, p.get("namespace") or "")
                if name == "exec_command":
                    label = command_label(obj(p.get("arguments")).get("cmd"))
                elif name == "exec" and isinstance(p.get("input"), str):
                    # Code-mode dispatches nested tools from this outer invocation.
                    for tool in ("apply_patch", "web__run", "view_image", "exec_command"):
                        if re.search(r"\btools\." + tool + r"\s*\(", p["input"]):
                            label = tool_label(tool)
                            break
                self.update("running", label, when)
        elif kind in {"function_call_output", "custom_tool_call_output"}:
            self.active_calls.discard(cid)
            if cid not in self.pending:
                return
            entry = self.pending[cid]
            if entry["name"] != "request_user_input_async" or obj(p.get("output")).get("accepted") is not True:
                self.pending.pop(cid)
                if self.status == "running":
                    self.update("running", "正在继续任务", when)

    def event(self, p, when):
        kind = p.get("type")
        if kind == "token_count":
            self.legacy_usage(p, when)
        elif kind in {"task_started", "turn_started"}:
            if self.turn != p.get("turn_id"):
                self.provisional.clear()
                self.provisional_write.clear()
                self.active_calls.clear()
                self.pending = {cid: item for cid, item in self.pending.items()
                                if item["name"] == "request_user_input_async"}
            self.turn = p.get("turn_id")
            self.human_turn = (p.get("turn_attribution") or {}).get("turn_trigger") in {"composer", "user"}
            self.update("running", "正在思考", when)
        elif kind in {"task_complete", "turn_complete", "turn_aborted", "task_aborted", "turn_failed"}:
            if p.get("turn_id") and self.turn and p["turn_id"] != self.turn:
                return
            self.active_calls.clear()
            completed = kind in {"task_complete", "turn_complete"}
            self.pending = {k: v for k, v in self.pending.items()
                            if completed and v["name"] == "request_user_input_async"}
            self.update("completed" if completed else "stopped", "本轮已完成" if completed else "本轮已停止", when)
        elif kind in {"exec_approval_request", "apply_patch_approval_request", "request_permissions", "request_user_input"}:
            self.request(p.get("call_id") or p.get("id"), kind, when)
        elif kind in {"exec_command_end", "patch_apply_end", "approval_resolved", "server_request_resolved"}:
            self.pending.pop(p.get("call_id") or p.get("id"), None)
            if self.status == "running":
                self.updated = when
        elif kind == "item_completed" and p.get("thread_id", self.tid) == self.tid and self.status == "running":
            item = p.get("item") or {}
            t = item.get("type")
            if t == "UserMessage" and item.get("client_id"):
                self.user_input(item.get("content") or [], when, True)
            if t == "CommandExecution":
                label = command_label(item.get("command"), item.get("parsed_cmd") or [])
            elif t == "McpToolCall":
                label = tool_label(item.get("tool") or "", item.get("server") or "")
            else:
                label = {"FileChange": "正在编辑文件", "ImageView": "正在查看图片",
                         "WebSearch": "正在查资料", "ImageGeneration": "正在生成图片",
                         "ContextCompaction": "正在整理上下文", "CollabAgentToolCall": "正在协调子任务",
                         "SubAgentActivity": "正在协调子任务"}.get(t)
            if label:
                self.update("running", label, when)
            elif t in {"Reasoning", "AgentMessage"}:
                self.updated = when  # Keep the most recent specific activity between tool calls.

    def ingest(self, row):
        event = row.get("type")
        p = row.get("payload")
        if not isinstance(p, dict):
            return
        if event == "session_meta":
            if p.get("id") == self.tid:
                self.project = short_text(Path(p.get("cwd") or "").name, 45) or "Codex"
                self.parent = p.get("parent_thread_id") or p.get("forked_from_id")
                self.hidden = p.get("thread_source") == "subagent" or isinstance(p.get("source"), dict) and "subagent" in p["source"]
                self.skip = max(0, int(p.get("subagent_history_start_ordinal") or 0))
                self.inherited = bool(self.parent and not self.skip)
                self.created = int(instant(p.get("timestamp")))
            return
        if self.inherited:
            # A user fork can replay parent records with NEW envelope timestamps.
            # Older Codex even rewrote item_completed.thread_id inside the copied turn.
            # started_at remains the original clock, so it can identify the first new turn.
            kind = p.get("type")
            if event == "event_msg" and kind == "token_count":
                self.remember_replayed_usage(p)
            if event == "event_msg" and kind == "thread_settings_applied" and p.get("thread_id") == self.tid:
                self.own_settings = True
            started = p.get("started_at")
            own_start = (isinstance(started, (int, float)) and self.created and started >= self.created)
            if not (event == "event_msg" and kind in {"task_started", "turn_started"}
                    and (own_start or (started is None and self.own_settings))):
                return
            self.inherited = False
        when = instant(row.get("timestamp"))
        if not when:
            return
        if event == "token_usage_record":
            self.usage_record(p, when)
        elif event == "event_msg":
            self.event(p, when)
        elif event == "response_item":
            self.response_item(p, when)

    def read(self, path):
        stat = path.stat()
        identity = stat.st_dev, stat.st_ino
        version = stat.st_size, stat.st_mtime_ns
        if self.identity == identity and version == self.observed:
            return
        with path.open("rb") as f:
            replaced = self.identity != identity or stat.st_size < self.position
            if not replaced and self.position and self.tail:
                f.seek(max(0, self.position - 128))
                signature = hashlib.sha256(f.read(min(128, self.position))).digest()
                replaced = signature != self.tail or stat.st_size == self.position
            if replaced:
                self.__init__(self.tid)
                self.identity = identity
            f.seek(self.position)
            while True:
                line = f.readline()
                if not line or not line.endswith(b"\n"):
                    break
                ordinal = self.ordinal
                self.ordinal += 1
                self.position = f.tell()
                if self.skip_replay(line, ordinal):
                    continue
                # Skip costly tool output / user-message payloads when no request needs a reply.
                header = line[:220]
                if b'"response_item"' in header:
                    if any(k in header for k in (b'"function_call_output"', b'"custom_tool_call_output"')):
                        match = re.search(rb'"call_id"\s*:\s*"([^"]{1,256})"', line[:2048])
                        cid = match[1].decode("utf-8", "replace") if match else None
                        self.active_calls.discard(cid)
                        if cid and cid not in self.pending:
                            continue
                    elif not self.pending and any(k in header for k in (b'"message"', b'"reasoning"')):
                        continue
                try:
                    self.ingest(json.loads(line))
                except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                    continue
            self.observed = version
            if self.position:
                f.seek(max(0, self.position - 128))
                self.tail = hashlib.sha256(f.read(min(128, self.position))).digest()

    def task(self, now, transcript=None):
        pending = list(self.pending.items())
        if self.archived:
            return None
        state, text, stamp = self.status, self.activity, self.updated
        request = None
        if pending:
            cid, entry = min(pending, key=lambda pair: pair[1]["time"])
            state = "waiting"
            text = "需要你回答" if entry["name"].startswith("request_user_input") else "需要你确认"
            stamp = entry["time"]
            request = hashlib.sha256((self.tid + ":" + cid).encode()).hexdigest()[:24]
        elif state == "running" and self.turn:
            try:
                from attention import pending_request
                observed = pending_request(self.tid, self.turn, self.active_calls, transcript=transcript)
            except (ImportError, OSError):
                observed = None
            if observed:
                state, text, stamp = "waiting", "需要你确认", observed["timestamp"]
                request = observed["id"]
        if state != "waiting" and (not state or now - stamp > RETAIN):
            return None
        if state == "running" and now - stamp > STALE_RUNNING:
            state, text = "stopped", "长时间没有新活动"
        tokens = self.usage.copy()
        if self.cache_write_all[0] and self.cache_write_all[0] == tokens["total"]:
            tokens["cacheWrite"] = self.cache_write_all[1]
        if self.unmeasured and not tokens["total"]:
            tokens = None
        return {"id": self.tid, "project": self.project, "name": self.name,
                "status": state, "activity": text, "updatedAt": iso(stamp),
                "requestId": request, "tokens": tokens}


def daily_usage(roll):
    days = {}
    for day, fields in roll.days.items():
        coverage, written = roll.cache_write_days.get(day, (0, 0))
        days[day] = {**fields, "cacheWrite": written if coverage == fields["total"] else None}
    for when in roll.unmeasured.values():
        day = datetime.fromtimestamp(when).date()
        if day not in days:
            days[day] = {**zeros(), "cacheWrite": None}
        days[day]["partial"] = True
    return days


def archived_days(tid, path):
    roll = Rollout(tid)
    def scan(stream):
        for ordinal, line in enumerate(stream):
            if not line.endswith(b"\n") or roll.skip_replay(line, ordinal):
                continue
            # The envelope and event discriminator precede potentially huge tool payloads.
            header = line[:240]
            if b'"session_meta"' not in header and b'"token_usage_record"' not in header:
                if b'"event_msg"' not in header or not any(marker in header for marker in (
                        b'"token_count"', b'"task_started"', b'"turn_started"', b'"thread_settings_applied"')):
                    continue
            try:
                roll.ingest(json.loads(line))
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                continue

    if path.suffix == ".zst":
        exe = shutil.which("zstd") or next((str(p) for p in (
            Path("/opt/homebrew/bin/zstd"), Path("/usr/local/bin/zstd")) if p.is_file()), None)
        if not exe:
            raise OSError("zstd unavailable")
        with subprocess.Popen([exe, "-dqc", "--", str(path)], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, bufsize=256*1024) as proc:
            with proc.stdout:
                scan(proc.stdout)
            if proc.wait():
                raise OSError("incomplete compressed archive")
    else:
        with path.open("rb") as stream:
            scan(stream)
    return daily_usage(roll)


def signature(path):
    st = path.stat()
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


class CodexHistory:
    """Index closed rollouts once. Live sessions continue through the incremental reader."""
    def __init__(self, home, cache):
        self.home, self.cache = home, cache
        self.sources, self.records = {}, {}
        self.inventory_incomplete = False
        self.scanned = -1
        self.lock = threading.Lock()
        self.worker = None
        self.retry = {}

    def discover(self, now):
        if self.scanned >= 0 and now - self.scanned < 15:
            return
        sources = {}
        available = False
        self.inventory_incomplete = False

        def unreadable(error):
            self.inventory_incomplete = True

        for base in ("sessions", "archived_sessions"):
            root = self.home / base
            if not root.is_dir():
                continue
            available = True
            paths = (Path(folder) / name
                     for folder, _, names in os.walk(root, onerror=unreadable)
                     for name in names if name.startswith("rollout-"))
            for path in paths:
                name = path.name[:-4] if path.suffix == ".zst" else path.name
                match = UUID_SUFFIX.search(name)
                if not match:
                    continue
                try:
                    tid = str(UUID(match[1]))
                    sig = signature(path)
                except FileNotFoundError:
                    continue
                except OSError:
                    self.inventory_incomplete = True
                    continue
                except ValueError:
                    continue
                current = sources.get(tid)
                if current is None or (path.suffix == ".jsonl", sig[-1]) > (current[0].suffix == ".jsonl", current[1][-1]):
                    sources[tid] = path, sig
        self.inventory_incomplete |= not available
        self.sources, self.scanned = sources, now

    def read_cache(self, tid, sig):
        if self.cache:
            try:
                data = json.loads((self.cache / tid).read_bytes())
                if data.get("version") == HISTORY_VERSION and tuple(data["sig"]) == sig:
                    days = {}
                    for key, row in data["days"].items():
                        if not isinstance(row, dict) or any(type(row[k]) is not int or row[k] < 0 for k in FIELDS):
                            return None
                        days[date.fromisoformat(key)] = row
                    return days
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                pass
        return None

    def save(self, tid, sig, days):
        if not self.cache:
            return
        try:
            self.cache.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.cache, delete=False) as stream:
                record = {"version": HISTORY_VERSION, "sig": sig, "days": {d.isoformat(): v for d, v in days.items()}}
                stream.write(json.dumps(record).encode())
            os.replace(stream.name, self.cache / tid)
        except OSError:
            pass  # The live projection also works when the cache directory is read-only.

    def project(self, sources):
        for tid, path, sig in sources:
            try:
                days = archived_days(tid, path)
                if signature(path) != sig:
                    continue  # A resumed thread or an archive being replaced will be rediscovered.
                self.save(tid, sig, days)
                with self.lock:
                    self.records[tid] = sig, days
            except OSError:
                with self.lock:
                    self.retry[tid] = time.monotonic() + 60

    def periods(self, live, now):
        self.discover(time.monotonic())
        ledgers = defaultdict(list)
        for roll in live.values():
            for day, row in daily_usage(roll).items():
                ledgers[day].append(row)
        missing, queue = [], []
        with self.lock:
            busy = self.worker and self.worker.is_alive()
            for tid, (path, sig) in self.sources.items():
                if tid in live:
                    continue
                hit = self.records.get(tid)
                if (not hit or sig != hit[0]) and not busy:
                    days = self.read_cache(tid, sig)
                    if days is not None:
                        self.records[tid] = hit = (sig, days)
                if hit and hit[0] == sig:
                    for day, row in hit[1].items():
                        ledgers[day].append(row)
                else:
                    missing.append(sig[-1])
                    if not busy and time.monotonic() >= self.retry.get(tid, 0):
                        queue.append((tid, path, sig))
            if queue:
                queue.sort(key=lambda item: item[2][-1], reverse=True)
                self.worker = threading.Thread(target=self.project, args=(queue,), name="codex-history", daemon=True)
                self.worker.start()
        values = period_totals({day: totals(rows) for day, rows in ledgers.items()}, now)
        starts = period_starts(now)
        unknown_dates = [day for day, rows in ledgers.items()
                         if day <= starts["day"] and any(row.get("partial") for row in rows)]
        if missing:
            unknown_dates.append(datetime.fromtimestamp(max(missing) / 1e9).date())
        latest = max(unknown_dates, default=None)
        partial = [name for name, start in starts.items() if self.inventory_incomplete
                   or (latest is not None and (start is None or latest >= start))]
        for period in partial:
            if not values[period]["total"]:
                values[period] = None
        return values, partial


class Collector:
    def __init__(self, codex_home=None, history_cache=None):
        self.home = Path(codex_home or os.environ.get("CODEX_HOME") or "~/.codex").expanduser().resolve()
        cache = Path(history_cache) if history_cache is not None else None
        if cache is None and (codex_home is None or self.home == Path.home() / ".codex"):
            zone = (os.environ.get("TZ") or str(Path("/etc/localtime").resolve())) + repr(time.tzname)
            key = hashlib.sha256((str(self.home) + zone).encode()).hexdigest()[:16]
            cache = Path.home() / "Library/Caches/TaskIsland" / f"codex-periods-v{HISTORY_VERSION}" / key
        self.history = CodexHistory(self.home, cache)
        self.files = {}
        self.inventory = {}
        self.discovered = -1
        self.history_day = None
        self.history_ids = set()
        self.parents = {}
        self.labels = {}
        self.lock = threading.Lock()

    def discover(self, now):
        paths = {}
        parents, labels = {}, {}
        midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
        cutoff = min(now - RETAIN, midnight.timestamp())
        if self.history_day != midnight.date():
            self.history_ids = history_candidates(self.home)
            self.history_day = midnight.date()
        keep = set(self.history_ids)
        keep.update(k for k, v in self.files.items() if v.pending or v.active_calls)
        # A writer lock only nominates an old file for inspection. Its transcript and
        # any bound permission observer still have to establish an actual outstanding request.
        keep.update(p.stem for p in (self.home / "thread-writer-locks").glob("*.lock"))
        roots = [self.home / "sessions", self.home / "archived_sessions"]
        dbs = sorted(self.home.glob("state_*.sqlite"), key=lambda p: int(p.stem[6:]) if p.stem[6:].isdigit() else -1, reverse=True)
        indexed = False
        for db in dbs:
            try:
                con = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=.25)
                try:
                    cols = {r[1] for r in con.execute("PRAGMA table_info(threads)")}
                    if not {"id", "rollout_path"} <= cols:
                        continue
                    safe_name = "NULL"
                    if {"name", "first_user_message", "title"} <= cols:
                        safe_name = ("CASE WHEN length(trim(name)) BETWEEN 1 AND 80 AND "
                                     "instr(lower(coalesce(first_user_message,'')),lower(trim(name)))=0 "
                                     "AND lower(trim(name)) != lower(trim(coalesce(title,''))) THEN trim(name) END")
                    archived = "archived" if "archived" in cols else "0"
                    for tid, value, label, hid in con.execute(f"SELECT id, rollout_path, {safe_name}, {archived} FROM threads"):
                        if not value:
                            continue
                        path = Path(value).resolve()
                        if not any(root in path.parents for root in roots):
                            continue
                        labels[tid] = (short_text(label, 80) or None, bool(hid))
                        paths[path] = (tid, *labels[tid])
                    edges = {r[1] for r in con.execute("PRAGMA table_info(thread_spawn_edges)")}
                    if {"parent_thread_id", "child_thread_id", "status"} <= edges:
                        parents = {child: (parent, status) for child, parent, status in con.execute(
                            "SELECT child_thread_id,parent_thread_id,status FROM thread_spawn_edges")}
                    indexed = True
                    break
                finally:
                    con.close()
            except (sqlite3.Error, OSError):
                continue
        # New sessions may reach disk before the SQLite index. A CLI without an index
        # may also resume a thread whose containing date directory is years old.
        if indexed:
            local_date = datetime.fromtimestamp(now).date()
            # The date of the directory can follow the local or UTC calendar.
            days = {local_date + timedelta(days=n) for n in (-2, -1, 0, 1)}
            candidates = (p for day in days for p in (roots[0] / day.strftime("%Y/%m/%d")).glob("rollout-*.jsonl"))
        else:
            candidates = roots[0].rglob("rollout-*.jsonl")
        for p in candidates:
            m = UUID_SUFFIX.search(p.name)
            if m:
                paths.setdefault(p, (m[1], None, False))
        for p in roots[1].glob("rollout-*.jsonl"):
            m = UUID_SUFFIX.search(p.name)
            if m:
                paths.setdefault(p, (m[1], None, True))
        result = {}
        for p, (tid, label, archived) in paths.items():
            try:
                norm = str(UUID(tid))
                modified = p.stat().st_mtime
                eligible = modified >= cutoff or (not archived and norm in keep)
                if eligible and (norm not in result or modified > result[norm][3]):
                    result[norm] = (p, label, archived, modified)
            except (ValueError, TypeError, OSError):
                continue
        self.parents, self.labels = parents, labels
        return result

    def snapshot(self):
        with self.lock:
            now, clock = time.time(), time.monotonic()
            if self.discovered < 0 or clock - self.discovered >= 2:
                self.inventory = self.discover(now)
                self.discovered = clock
                self.files = {k: v for k, v in self.files.items() if k in self.inventory}
            rows, children = {}, []
            live = {}
            for tid, (path, label, archived, _) in self.inventory.items():
                roll = self.files.setdefault(tid, Rollout(tid))
                try:
                    roll.read(path)
                except OSError:
                    continue
                roll.name, roll.archived = label, archived
                live[tid] = roll
                task = roll.task(now, path)
                if task is not None:
                    if not roll.hidden:
                        rows[tid] = task
                    elif task["status"] == "waiting":
                        children.append((roll, task))
            # Keep each requesting subagent visible even if its siblings or parent
            # also need input. Opening the row leads to the parent Codex conversation.
            for roll, task in children:
                parent_id, visited = roll.tid, set()
                unavailable = False
                while parent_id not in visited:
                    visited.add(parent_id)
                    ancestor = self.files.get(parent_id)
                    fallback = ancestor.parent if ancestor and ancestor.hidden else None
                    root, edge = self.parents.get(parent_id, (fallback, "open"))
                    metadata = self.labels.get(parent_id, (None, False))
                    if edge == "closed" or metadata[1] or ancestor and ancestor.archived:
                        unavailable = True
                        break
                    if not root:
                        break
                    parent_id = root
                if unavailable:
                    continue
                task["openThreadId"] = parent_id
                parent = self.files.get(parent_id)
                label = self.labels.get(parent_id, (None, False))[0] or (parent.name if parent else None)
                task["name"] = (label or roll.project) + " · 子任务"
                rows[roll.tid] = task
            order = {"waiting": 0, "running": 1, "completed": 2, "stopped": 2}
            tasks = sorted(rows.values(), key=lambda r: r["updatedAt"], reverse=True)
            tasks.sort(key=lambda r: order[r["status"]])
            windows, partial = self.history.periods(live, now)
            day = windows["day"]
            total = None
            if day:
                total = {k: day[k] for k in FIELDS}
                if day["total"] and day.get("cacheWrite") is not None:
                    total["cacheWrite"] = day["cacheWrite"]
            return {"schema": 1, "updatedAt": iso(now), "tasks": tasks,
                    "usage": {"today": total, "periods": windows, "partialPeriods": partial,
                              "timezone": datetime.fromtimestamp(now).astimezone().tzname() or "local"}}
