"""Read Antigravity CLI's local summary index, typed steps and structured transcripts."""
from __future__ import annotations

import fcntl
import json
import sqlite3
import struct
import sys
import time
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse
from uuid import UUID

from periods import WINDOWS, period_starts, period_totals


RUNNING = {"CASCADE_RUN_STATUS_RUNNING", "CASCADE_RUN_STATUS_BUSY"}
WAITING_STEP = 9  # CORTEX_STEP_STATUS_WAITING (agy 1.5).
QUESTIONS = {"ask_question", "ask_user_question", "request_user_input"}
PERMISSION_TOOLS = {
    "run_command", "ask_permission", "request_permission", "write_to_file",
    "replace_file_content", "multi_replace_file_content", "read_url_content",
    "view_file", "browser_subagent", "execute_terminal_command",
}
TOOL_LABELS = {
    "run_command": "正在运行命令", "execute_terminal_command": "正在运行命令",
    "view_file": "正在查看文件", "list_dir": "正在查看目录",
    "find_by_name": "正在查找文件", "grep_search": "正在搜索代码",
    "write_to_file": "正在写入文件", "replace_file_content": "正在修改文件",
    "multi_replace_file_content": "正在修改文件", "browser_subagent": "正在操作浏览器",
}


def _time(value):
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.timestamp() if stamp.tzinfo else None
    except (ValueError, TypeError, AttributeError, OverflowError):
        return None


def _varint(blob, offset):
    value = 0
    for shift in range(0, 70, 7):
        byte = blob[offset]
        offset += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, offset
    raise ValueError("invalid protobuf varint")


def _wire_fields(payload):
    # Skip unknown fields (including all strings/headers) without decoding their contents.
    blob = memoryview(payload)
    offset = 0
    while offset < len(blob):
        key, offset = _varint(blob, offset)
        field, wire = key >> 3, key & 7
        if not field:
            raise ValueError("invalid protobuf key")
        if wire == 0:
            value, offset = _varint(blob, offset)
            yield field, wire, value
        elif wire == 2:
            length, offset = _varint(blob, offset)
            end = offset + length
            if end > len(blob):
                raise ValueError("truncated protobuf field")
            yield field, wire, blob[offset:end]
            offset = end
        elif wire in (1, 5):
            offset += 8 if wire == 1 else 4
            if offset > len(blob):
                raise ValueError("truncated protobuf field")
        else:
            raise ValueError("unsupported protobuf type")


def _native_details(metadata, counts):
    # CortexStepMetadata.model_usage (9) contains ModelUsageStats. Trust the
    # extra counters only if the three independently readable transcript counts match.
    try:
        for field, wire, payload in _wire_fields(metadata):
            if (field, wire) != (9, 2):
                continue
            usage = {key: value for key, typ, value in _wire_fields(payload)
                     if typ == 0 and key in (2, 3, 4, 5, 9)}
            if usage and tuple(usage.get(k, 0) for k in (2, 5, 3)) == counts[1:4]:
                return usage.get(9, 0), usage.get(4, 0)
    except (IndexError, TypeError, ValueError):
        pass
    return None, None


def _native_step(metadata):
    # Planner step metadata fields 1 (created_at) and 9 (model_usage).
    # Transcript timestamps express this same creation time in whole seconds.
    try:
        fields = {k: {n: value for n, wire, value in _wire_fields(message) if wire == 0}
                  for k, typ, message in _wire_fields(metadata) if typ == 2 and k in (1, 9)}
        stamp = fields.get(1, {}).get(1)
        if stamp is None or not 0 < stamp < 253402300800:
            return None, None
        usage = fields.get(9, {})
        if not any(k in usage for k in (2, 3, 4, 5, 9)):
            return stamp, None
        return stamp, (stamp, usage.get(2, 0), usage.get(5, 0), usage.get(3, 0),
                       usage.get(9, 0), usage.get(4, 0))
    except (IndexError, TypeError, ValueError):
        return None, None


def _token_counts(records):
    """AGY reports uncached input and cache reads separately; normalize to inclusive input."""
    rows = list(records)
    input_tokens = sum(r[1] + r[2] + (r[5] or 0) for r in rows)
    output = sum(r[3] for r in rows)
    result = {"input": input_tokens, "cached": sum(r[2] for r in rows),
              "output": output, "reasoning": None, "total": input_tokens + output}
    if rows and all(r[4] is not None for r in rows):
        result["reasoning"] = sum(r[4] for r in rows)
        result["cacheWrite"] = sum(r[5] for r in rows)
    return result


def _safe_text(value, limit=70):
    if not isinstance(value, str):
        return None
    if len(value) > limit or not value.strip() or not value.isprintable():
        return None
    return value.strip()


def _project(uris):
    try:
        for uri in json.loads(uris):
            url = urlparse(uri)
            if url.scheme == "file" and not url.netloc:
                name = _safe_text(Path(unquote(url.path)).name)
                if name:
                    return name
    except (TypeError, ValueError, AttributeError):
        pass
    return "Antigravity"


def _db(path):
    con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.15)
    con.row_factory = sqlite3.Row
    return con


class Transcript:
    """Tailed by inode and complete lines. Only counts and standardized tool names survive."""
    def __init__(self):
        self.identity = None
        self.offset = 0
        self.mtime_ns = -1
        self.usage = {}
        self.responses = {}
        self.native_usage = {}
        self.native_missing = {}
        self.native_steps = 0
        self.tool_steps = {}
        self.last_kind = None
        self.latest = 0.0
        self.title_is_prompt = False
        self.title = None
        self.metadata_version = None

    def read(self, path, title):
        stat = path.stat()
        ident = (stat.st_dev, stat.st_ino)
        if (ident != self.identity or stat.st_size < self.offset or title != self.title
                or (stat.st_size == self.offset and stat.st_mtime_ns != self.mtime_ns)):
            self.__init__()
            self.identity, self.title = ident, title
        if stat.st_size == self.offset and stat.st_mtime_ns == self.mtime_ns:
            return
        with path.open("rb") as stream:
            stream.seek(self.offset)
            for line in stream:
                if not line.endswith(b"\n"):
                    break
                self.offset += len(line)
                try:
                    step = json.loads(line)
                except (ValueError, UnicodeDecodeError):
                    continue
                if not isinstance(step, dict):
                    continue
                idx = step.get("step_index")
                if type(idx) != int or idx < 0:
                    continue
                kind = step.get("type")
                self.last_kind = kind
                when = _time(step.get("created_at"))
                self.latest = max(self.latest, when or 0)
                if kind == "USER_INPUT" and title:
                    content = step.get("content")
                    if isinstance(content, str) and title.casefold() in content.casefold():
                        self.title_is_prompt = True
                calls = step.get("tool_calls")
                if isinstance(calls, list):
                    known = TOOL_LABELS.keys() | QUESTIONS | PERMISSION_TOOLS
                    # Preserve positions for parallel tool calls without retaining user-controlled names.
                    self.tool_steps[idx] = tuple(
                        c.get("name") if isinstance(c, dict) and c.get("name") in known else None for c in calls)
                if kind == "PLANNER_RESPONSE" and step.get("status") == "DONE":
                    self.responses[idx] = when
                if when and all(type(step.get(k)) is int and step[k] >= 0
                                for k in ("input_tokens", "cache_read_tokens", "output_tokens")):
                    self.usage[idx] = (when, step["input_tokens"], step["cache_read_tokens"], step["output_tokens"], None, None)
        self.mtime_ns = stat.st_mtime_ns

    def enrich(self, path):
        def file_stamp(file):
            try:
                stat = file.stat()
                return stat.st_ino, stat.st_mtime_ns, stat.st_size
            except OSError:
                return None
        version = file_stamp(path), file_stamp(Path(str(path) + "-wal")), self.offset
        if version == self.metadata_version:
            return
        native, missing = {}, {}
        step_count = 0
        try:
            with closing(_db(path)) as db:
                columns = {row["name"] for row in db.execute("PRAGMA table_info(steps)")}
                typed = "step_type" in columns
                if "metadata" in columns:
                    # Query only model response metadata from changed databases. Canceled
                    # responses can contain real usage and be absent from the transcript.
                    clause = " WHERE step_type=15" if typed else ""
                    query = "SELECT idx, status, CASE WHEN length(metadata)<=524288 THEN metadata END FROM steps" + clause
                    for idx, status, blob in db.execute(query):
                        if idx in self.usage:
                            original = self.usage[idx]
                            reasoning, written = _native_details(blob, original)
                            native[idx] = (*original[:4], reasoning, written)
                        elif typed:
                            stamp, counts = _native_step(blob)
                            if counts:
                                native[idx] = counts
                            elif status == 3:
                                missing[idx] = stamp
                    if typed:
                        step_count = db.execute("SELECT count(*) FROM steps").fetchone()[0]
        except sqlite3.Error:
            # Retry transient read failures on the next poll. Absent databases have
            # a stable stat key, so historical missing databases are not reopened.
            if version[0] is not None:
                return
        self.native_usage, self.native_missing, self.native_steps = native, missing, step_count
        self.metadata_version = version

    def tool_for(self, idx):
        calls_before = [key for key in self.tool_steps if key < idx]
        if calls_before:
            prev = max(calls_before)
            position = idx - prev - 1
            if position < len(self.tool_steps[prev]):
                return self.tool_steps[prev][position]
        return None


class AgySource:
    def __init__(self, home=None, now=time.time):
        self.home = (Path(home) if home is not None else Path.home() / ".gemini/antigravity-cli").absolute()
        self.now = now
        self.transcripts = {}
        self.owners = set()
        self.owners_at = None

    def _refresh_owners(self, now):
        # Darwin F_GETLK observes a conflicting native flock without acquiring any lock.
        # A shared TUI/CLI can reset the index to IDLE while a sibling still has its prompt open.
        if self.owners_at is not None and 0 <= now - self.owners_at < 2:
            return
        self.owners_at, self.owners = now, set()
        if sys.platform != "darwin":
            return
        inquiry = struct.pack("qqihh", 0, 0, 0, fcntl.F_WRLCK, 0)
        for path in (self.home / "presence").glob("*.lock"):
            try:
                with path.open("rb") as stream:
                    answer = fcntl.fcntl(stream, fcntl.F_GETLK, inquiry)
                if struct.unpack("qqihh", answer)[3] != fcntl.F_UNLCK:
                    self.owners.add(str(UUID(path.stem)))
            except (OSError, ValueError):
                continue

    def _state(self, row, tx, now):
        raw = row["status"]
        cid = row["conversation_id"]
        if row["killed"] or raw == "CASCADE_RUN_STATUS_CANCELING":
            return "stopped", "任务已停止", None
        changed = max(_time(row["last_modified_time"]) or 0, tx.latest)
        active = raw in RUNNING
        if active and now - changed > 15 * 60 and cid not in self.owners:
            return "stopped", "会话已离线", None
        path = self.home / "conversations" / (cid + ".db")
        try:
            with closing(_db(path)) as con:
                steps = con.execute("""SELECT idx,status FROM steps WHERE status IN (2,8,9)
                    OR idx=(SELECT max(idx) FROM steps) ORDER BY idx DESC""").fetchall()
            for step in steps:
                idx = step["idx"]
                tool = tx.tool_for(idx)
                if (step["status"] == WAITING_STEP and tool in QUESTIONS | PERMISSION_TOOLS
                        and (active or cid in self.owners)):
                    # Another CLI can reset the global index to IDLE while this TUI still
                    # owns its lock and its native step remains blocked on a permission.
                    label = "需要你回答" if tool in QUESTIONS else "需要你确认"
                    return "waiting", label, f"{cid}:{idx}"
            if not active and steps and steps[0]["status"] in (6, 7, 12):
                return "stopped", "本轮出错" if steps[0]["status"] == 7 else "任务已停止", None
            if steps and active:
                active_tool = tx.tool_for(steps[0]["idx"])
                if active_tool in TOOL_LABELS:
                    return "running", TOOL_LABELS[active_tool], None
        except sqlite3.Error:
            pass
        if active:
            return "running", "正在处理任务", None
        if tx.last_kind == "ERROR_MESSAGE":
            return "stopped", "本轮出错", None
        if raw == "CASCADE_RUN_STATUS_IDLE":
            return "completed", "本轮已完成", None
        return "stopped", "暂无活动", None

    def snapshot(self):
        now = self.now()
        starts = period_starts(now)
        tasks = []
        db = self.home / "conversation_summaries.db"

        def unavailable(note):
            return {"tasks": [], "today": None, "periods": dict.fromkeys(WINDOWS),
                    "partialPeriods": list(WINDOWS), "status": "unavailable", "note": note}

        if not db.is_file():
            return unavailable("尚未发现 agy 会话")
        try:
            with closing(_db(db)) as conn:
                self._refresh_owners(now)
                columns = {row["name"] for row in conn.execute("PRAGMA table_info(conversation_summaries)")}
                parent = "parent_conversation_id" if "parent_conversation_id" in columns else "NULL"
                rows = conn.execute(f"""SELECT conversation_id, workspace_uris, title, status,
                    last_modified_time, killed, step_count, {parent} AS parent FROM conversation_summaries
                    ORDER BY last_modified_time DESC""").fetchall()
        except sqlite3.Error:
            return unavailable("agy 索引暂不可读")
        parents = {row["conversation_id"]: row["parent"] for row in rows if row["parent"]}

        def lineage(cid):
            seen = set()
            while cid in parents and cid not in seen:
                seen.add(cid)
                cid = parents[cid]
            return cid

        observed = set()
        records, missing = {}, {}
        unknown_dates = False
        for row in rows:
            cid = row["conversation_id"]
            try:
                if str(UUID(cid)) != cid:
                    continue
            except (TypeError, ValueError, AttributeError):
                continue
            observed.add(cid)
            title = _safe_text(row["title"])
            tx = self.transcripts.setdefault(cid, Transcript())
            path = self.home / "brain" / cid / ".system_generated/logs/transcript.jsonl"
            try:
                tx.read(path, title)
                have_transcript = True
            except OSError:
                if not path.exists() and tx.identity is not None:
                    tx = self.transcripts[cid] = Transcript()
                have_transcript = False
            tx.enrich(self.home / "conversations" / (cid + ".db"))
            ledger = {**tx.usage, **tx.native_usage}
            changed = max(_time(row["last_modified_time"]) or 0, tx.latest)
            root = lineage(cid)
            # Explicitly linked forks can replay whole steps. Unrelated sessions
            # have independent step indices and must always count separately.
            for idx, value in ledger.items():
                if value[0] <= now:
                    key = (root, idx, value[0])
                    if key not in records or value[4] is not None:
                        records[key] = value
            gaps = {**tx.native_missing, **tx.responses}
            for idx in gaps.keys() - ledger.keys():
                stamp = gaps[idx] or changed
                if 0 < stamp <= now:
                    missing[root, idx, stamp] = datetime.fromtimestamp(stamp).date()
                elif not stamp:
                    unknown_dates = True
            if not have_transcript and tx.native_steps < (row["step_count"] or 0):
                if 0 < changed <= now:
                    missing[cid, None, changed] = datetime.fromtimestamp(changed).date()
                elif not changed:
                    unknown_dates = True
            if changed < now - 86400 and cid not in self.owners:
                continue
            state, activity, request = self._state(row, tx, now)
            if changed < now - 86400 and state not in {"running", "waiting"}:
                continue
            tasks.append({"id": cid, "project": _project(row["workspace_uris"]),
                          "name": title if not tx.title_is_prompt and tx.identity else None,
                          "status": state, "activity": activity,
                          "updatedAt": datetime.fromtimestamp(changed, timezone.utc).isoformat().replace("+00:00", "Z"),
                          "requestId": request, "tokens": _token_counts(ledger.values()) if ledger else None})
        self.transcripts = {key: value for key, value in self.transcripts.items() if key in observed}
        by_day = defaultdict(list)
        for value in records.values():
            by_day[datetime.fromtimestamp(value[0]).date()].append(value)
        missing_days = {day for key, day in missing.items() if key not in records}
        days = {day: _token_counts(values) for day, values in by_day.items()}
        for day in missing_days:
            days.setdefault(day, None)
        periods = period_totals(days, now)
        partial = [w for w, start in starts.items() if unknown_dates or
                   any(start is None or day >= start for day in missing_days)]
        if unknown_dates:
            for w, start in starts.items():
                if not any(start is None or day >= start for day in by_day):
                    periods[w] = None
        today = (_token_counts(by_day[starts["day"]]) if periods["day"] is not None else None)
        return {"tasks": tasks, "today": today, "periods": periods, "partialPeriods": partial,
                "status": "partial" if "day" in partial else "ready",
                "note": "部分会话缺少用量" if partial else "本机 agy 会话 · 输入含缓存读取"}
