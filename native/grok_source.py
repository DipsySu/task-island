"""Read Grok Build's local session events and native per-turn token accounting."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
import hashlib
import json
import os
import subprocess
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

from collector import instant, iso, short_text
from periods import WINDOWS, period_starts, period_totals, totals


FIELDS = {"input": "inputTokens", "cached": "cachedReadTokens", "cacheWrite": "cacheCreationTokens",
          "output": "outputTokens", "reasoning": "reasoningTokens", "total": "totalTokens"}
PERMISSION_SETTLE = 1.0
RECENT = 24 * 3600
PHASES = {"waiting_for_model": "正在等待模型", "streaming_reasoning": "正在思考",
          "streaming_text": "正在生成回复"}
TOOLS = {"run_terminal_command": "正在运行命令", "read_file": "正在查看文件",
         "search_replace": "正在编辑文件", "write": "正在编辑文件", "list_dir": "正在查看目录",
         "grep": "正在查找代码", "web_fetch": "正在查资料", "spawn_subagent": "正在协调子任务",
         "ask_user_question": "需要你回答", "bash": "正在运行命令"}
QUESTIONS = {"ask_user_question", "askuserquestion"}


def counts(raw):
    if not isinstance(raw, dict) or not any(v in raw for v in FIELDS.values()):
        return None
    return {k: raw[n] if type(raw.get(n)) is int and raw[n] >= 0 else None for k, n in FIELDS.items()}


def total_counts(rows):
    if not rows:
        return dict.fromkeys(FIELDS, 0)
    return {k: sum(r[k] for r in rows) if all(r and r[k] is not None for r in rows) else None
            for k in FIELDS}


def completion_matches(primary, secondary):
    # Both clocks describe the same completion (native endedAt versus ACP/event
    # delivery time). Pair each completion at most once, nearest timestamp first.
    ordered = sorted((stamp, i) for i, stamp in enumerate(primary))
    primary = [stamp for stamp, _ in ordered]
    candidates = []
    for i, stamp in enumerate(secondary):
        for j in range(bisect_left(primary, stamp - 2), bisect_right(primary, stamp + 2)):
            candidates.append((abs(primary[j] - stamp), i, j))
    matched, used = {}, set()
    for _, i, j in sorted(candidates):
        if i not in matched and j not in used:
            matched[i] = ordered[j][1]
            used.add(j)
    return matched


def file_key(path):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def json_file(path):
    try:
        with path.open("rb") as stream:
            return json.load(stream)
    except (OSError, ValueError):
        return None


def display_title(folder, summary):
    # generated_title is Grok's dedicated display label. Its session_summary can
    # be the first prompt. Never use that field or a transcript excerpt as a fallback.
    value = summary.get("generated_title")
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 160 or "\n" in value:
        return None
    title = short_text(value, 70)
    if any(mark in title for mark in ("`", "$(", "://", " --")):
        return None

    def comparable(text):
        return "".join(c for c in text.casefold() if c.isalnum())

    needle = comparable(title)
    if len(needle) < 2:
        return None
    # Several user records may precede the first model turn. Compare locally
    # (including truncated/folded copies), discarding the text immediately.
    saw_user = False
    remaining = 512 * 1024
    try:
        with (folder / "chat_history.jsonl").open("rb") as stream:
            for _ in range(64):
                raw = stream.readline(remaining + 1)
                remaining -= len(raw)
                if remaining < 0 or raw and not raw.endswith(b"\n"):
                    return None
                if not raw:
                    break
                row = json.loads(raw)
                if not isinstance(row, dict):
                    return None
                if row.get("type") in ("assistant", "reasoning", "tool"):
                    break
                if row.get("type") != "user":
                    continue
                content = row.get("content")
                parts = [content] if isinstance(content, str) else [
                    item.get("text") for item in (content or []) if isinstance(item, dict)]
                text = comparable(" ".join(part for part in parts if isinstance(part, str)))
                if text:
                    saw_user = True
                    if needle in text or text in needle:
                        return None
            else:
                return None
    except (OSError, ValueError, TypeError):
        return None
    return title if saw_user else None


def reading_sessions(sessions):
    """An idle permission dialog can keep its event file open across days."""
    try:
        proc = subprocess.run(["/usr/sbin/lsof", "-nP", "-w", "-a", "-u", str(os.getuid()),
                               "-c", "grok", "-Fn"], capture_output=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode not in (0, 1):
        return None
    prefix = (str(sessions) + "/").encode()
    return {os.fsdecode(line).split("/")[-2] for line in proc.stdout.splitlines()
            if line.startswith(b"n" + prefix) and line.endswith(b"/events.jsonl")}


class Cursor:
    def __init__(self):
        self.inode = None
        self.offset = 0
        self.mtime = None

    def consume(self, path, key, apply, reset, marker=None):
        if not key:
            if self.inode is not None:
                self.inode, self.offset, self.mtime = None, 0, None
                reset()
            return
        inode, size, mtime = key[:2], key[2], key[3]
        if inode != self.inode or size < self.offset or size == self.offset and self.mtime != mtime:
            self.offset = 0
            reset()
        self.inode, self.mtime = inode, mtime
        if self.offset == size:
            return
        with path.open("rb") as stream:
            stream.seek(self.offset)
            while stream.tell() < size:
                raw = stream.readline()
                if not raw.endswith(b"\n"):
                    break
                self.offset = stream.tell()
                if marker and marker not in raw:
                    continue
                try:
                    record = json.loads(raw)
                    if isinstance(record, dict):
                        apply(record)
                except (ValueError, TypeError, AttributeError, OverflowError):
                    continue


class Session:
    def __init__(self, folder):
        self.folder = folder
        self.id = folder.name
        self.project = short_text(Path(unquote(folder.parent.name)).name, 72) or "Grok"
        self.name = None
        self.summary_key = self.usage_key = None
        self.fork_time = 0
        self.usage = {}
        self.have_native = False
        self.event_cursor = Cursor()
        self.update_cursor = Cursor()
        self.fallback = {}
        self.reset_events()

    def reset_events(self):
        self.completions = set()
        self.foreign_turn = False
        self.reset_turn()

    def reset_turn(self):
        self.stamp = 0
        self.status = None
        self.activity = None
        self.pending = {}
        self.question = None

    def request_id(self, ts, tool, kind):
        value = (self.id, ts, tool, kind, self.event_cursor.offset)
        return hashlib.sha256(repr(value).encode()).hexdigest()[:28]

    def event(self, row):
        ts = instant(row.get("ts"))
        if not ts or ts < self.fork_time:
            return
        kind = row.get("type")
        tool = (row.get("tool_name") or "").lower()
        if kind == "turn_started":
            self.foreign_turn = row.get("session_id", self.id) != self.id
            if self.foreign_turn:
                return
            self.reset_turn()
            self.status, self.activity = "running", "正在准备"
        elif self.foreign_turn:
            return
        elif kind == "turn_ended":
            if row.get("outcome") == "completed":
                self.completions.add(ts)
            self.status = "completed" if row.get("outcome") == "completed" else "stopped"
            self.activity = "本轮已完成" if self.status == "completed" else "本轮已停止"
            self.pending.clear()
            self.question = None
        elif self.status != "running":
            return
        elif kind == "phase_changed" and row.get("phase") in PHASES:
            self.activity = PHASES[row["phase"]]
        elif kind == "tool_started":
            self.activity = TOOLS.get(tool, "正在调用工具")
            if tool in QUESTIONS:
                self.question = (ts, self.request_id(ts, tool, "question"))
        elif kind == "permission_requested":
            self.pending.setdefault(tool, []).append((ts, self.request_id(ts, tool, "permission")))
        elif kind == "permission_resolved":
            queue = self.pending.get(tool)
            if queue:
                queue.pop(0)
                if not queue:
                    del self.pending[tool]
        elif kind == "tool_completed":
            self.pending.pop(tool, None)
            if tool in QUESTIONS:
                self.question = None
            self.activity = "正在处理工具结果"
        else:
            return
        self.stamp = ts

    def fallback_update(self, entry):
        params = entry.get("params") or {}
        update = params.get("update") or {}
        if params.get("sessionId") != self.id or update.get("sessionUpdate") != "turn_completed":
            return
        meta = params.get("_meta") or {}
        ms = meta.get("agentTimestampMs")
        ts = ms / 1000 if isinstance(ms, (int, float)) else entry.get("timestamp", 0)
        if not isinstance(ts, (float, int)) or ts < self.fork_time:
            return
        key = update.get("prompt_id") or meta.get("eventId") or ts
        raw = update.get("usage") or {}
        record = counts(raw)
        previous = self.fallback.get(key)
        if previous:
            ts = min(ts, previous[0])
            if record is None or record["total"] is None:
                record = previous[1] or record
        self.fallback[key] = (ts, record, bool(raw.get("usageIsIncomplete")))

    def refresh(self, keys):
        if keys["summary"] != self.summary_key:
            doc = json_file(self.folder / "summary.json")
            if isinstance(doc, dict):
                self.name = display_title(self.folder, doc)
                cut = instant(doc.get("forked_at")) if doc.get("parent_session_id") else 0
                if cut != self.fork_time:
                    self.fork_time = cut
                    self.event_cursor = Cursor()
                    self.reset_events()
                    self.update_cursor = Cursor()
                    self.clear_updates()
                    self.usage_key = None
                self.summary_key = keys["summary"]
        self.event_cursor.consume(self.folder / "events.jsonl", keys["events"], self.event, self.reset_events)
        if keys["usage"] != self.usage_key or not keys["usage"]:
            doc = json_file(self.folder / "usage.json") if keys["usage"] else None
            if doc is None and keys["usage"] and self.have_native:
                return  # Briefly incomplete rewrite; keep the last successfully parsed values.
            if isinstance(doc, dict) and doc.get("sessionId") == self.id and isinstance(doc.get("turns"), list):
                usage = {}
                for turn in doc["turns"]:
                    if not isinstance(turn, dict):
                        continue
                    ts = instant(turn.get("endedAt"))
                    if ts and ts >= self.fork_time:
                        key = turn.get("turnNumber")
                        if type(key) is not int:
                            key = ("timestamp", ts)
                        if key not in usage or ts >= usage[key][0]:
                            usage[key] = (ts, counts(turn), bool(turn.get("usageIsIncomplete")))
                self.usage, self.have_native = usage, True
            else:
                self.have_native = False
            self.usage_key = keys["usage"]
        self.update_cursor.consume(self.folder / "updates.jsonl", keys["updates"], self.fallback_update,
                                   self.clear_updates, marker=b'"turn_completed"')

    def clear_updates(self):
        self.fallback.clear()

    def result(self, now, owners, copies):
        # A moved or copied workspace can retain two ledgers for the same UUID.
        # Native turn numbers and ACP prompt IDs remain scoped to that UUID.
        native, fallback, ends = {}, {}, set()
        for copy in copies:
            if copy.have_native:
                native.update(copy.usage)
            fallback.update(copy.fallback)
            ends.update(copy.completions)
        native, fallback = list(native.values()), list(fallback.values())
        matched = completion_matches((r[0] for r in native), [r[0] for r in fallback])
        values = list(native)
        for i, (stamp, record, flag) in enumerate(fallback):
            if i not in matched:
                values.append((stamp, record, flag))
                continue
            idx = matched[i]
            end, original, incomplete = native[idx]
            if record and record["total"] is not None and (
                    not original or original["total"] is None or incomplete and not flag):
                values[idx] = end, record, flag
        ends = list(ends)
        measured = completion_matches((r[0] for r in values), ends)
        missing = [ts for i, ts in enumerate(ends) if i not in measured]
        if self.status is None and values:
            stamp = max(ts for ts, _, _ in values)
            state, activity = "completed", "本轮已结束"
        else:
            stamp, state, activity = self.stamp, self.status, self.activity
        request_id = None
        if state == "running":
            present = owners is None or self.id in owners
            if now - stamp > 90 and not present:
                state, activity = "stopped", "进程已结束"
            else:
                waiting = min((entry for queue in self.pending.values() for entry in queue), default=None)
                if waiting and now - waiting[0] >= PERMISSION_SETTLE:
                    state, activity, request_id, stamp = "waiting", "需要你确认", waiting[1], waiting[0]
                elif self.question and now - self.question[0] >= PERMISSION_SETTLE:
                    state, activity, request_id, stamp = "waiting", "需要你回答", self.question[1], self.question[0]
        if now - stamp > RECENT and not (state in {"running", "waiting"} and owners and self.id in owners):
            state = None
        tokens = total_counts([record for _, record, _ in values]) if values else None
        task = ({"id": self.id, "project": self.project, "name": self.name, "status": state, "activity": activity,
                 "updatedAt": iso(stamp), "requestId": request_id, "tokens": tokens} if state else None)
        return task, values, missing


class GrokSource:
    def __init__(self, home=None, clock=time.time, owner_probe=reading_sessions):
        self.home = Path(home or os.environ.get("GROK_HOME") or Path.home() / ".grok").expanduser()
        self.clock = clock
        self.owner_probe = owner_probe
        self.owners = None
        self.next_owner_poll = 0
        self.cache = {}

    def snapshot(self):
        sessions = self.home / "sessions"
        if not sessions.is_dir():
            return {"tasks": [], "today": None, "periods": dict.fromkeys(WINDOWS), "partialPeriods": list(WINDOWS),
                    "status": "unavailable", "note": "未发现 Grok Build 会话目录"}
        now = self.clock()
        starts = period_starts(now)
        if now >= self.next_owner_poll:
            self.owners = self.owner_probe(sessions)
            self.next_owner_poll = now + 30
        tasks, retained = [], set()
        by_id = defaultdict(list)
        by_day = defaultdict(list)
        missing_days = set()
        unreadable = False
        for workspace in sessions.iterdir():
            if not workspace.is_dir():
                continue
            for folder in workspace.iterdir():
                try:
                    if str(uuid.UUID(folder.name)) != folder.name or not folder.is_dir():
                        continue
                except ValueError:
                    continue
                try:
                    keys = {n: file_key(folder / (n + ext)) for n, ext in
                            (("summary", ".json"), ("usage", ".json"), ("events", ".jsonl"), ("updates", ".jsonl"))}
                    retained.add(folder)
                    if folder not in self.cache:
                        self.cache[folder] = Session(folder)
                    session = self.cache[folder]
                    session.refresh(keys)
                    by_id[session.id].append(session)
                except (OSError, ValueError, TypeError):
                    unreadable = True
                    continue
        for copies in by_id.values():
            copies.sort(key=lambda session: (session.stamp, session.usage_key or (), session.folder))
            task, records, missing = copies[-1].result(now, self.owners, copies)
            if task:
                tasks.append(task)
            for ts, record, flag in records:
                if ts <= now:
                    day = datetime.fromtimestamp(ts).date()
                    by_day[day].append(record)
                    if flag or not record or record["total"] is None:
                        missing_days.add(day)
            missing_days.update(datetime.fromtimestamp(ts).date() for ts in missing if ts <= now)
        self.cache = {p: c for p, c in self.cache.items() if p in retained}
        days = {day: totals(rows) for day, rows in by_day.items()}
        for day in missing_days:
            days.setdefault(day, None)
        periods = period_totals(days, now)
        partial = [w for w, start in starts.items() if unreadable or
                   any(start is None or day >= start for day in missing_days)]
        if unreadable:
            for w, start in starts.items():
                if not any(value and (start is None or d >= start) for d, value in days.items()):
                    periods[w] = None
        today = periods["day"] if periods["day"] is not None else dict.fromkeys(FIELDS)
        return {"tasks": tasks, "today": today, "periods": periods, "partialPeriods": partial,
                "status": "partial" if "day" in partial else "ready",
                "note": "Grok Build 本机会话，部分回合用量不完整" if partial else "Grok Build 本机会话，按回合结束时间计量"}
