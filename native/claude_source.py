"""Read Claude Code's own usage records and native session registry, without hooks."""
import hashlib
import json
import os
import subprocess
import time
from collections import defaultdict, namedtuple
from datetime import datetime, timezone
from functools import cached_property, lru_cache
from pathlib import Path
from uuid import UUID

from periods import WINDOWS, period_starts, period_totals

FIELDS = ("input", "cached", "cacheWrite", "output", "reasoning", "total")
Measurement = namedtuple("Measurement", FIELDS)
ACTIVITY = {"Bash": "正在运行命令", "Read": "正在读取文件", "Glob": "正在查找文件",
            "Grep": "正在搜索代码", "Write": "正在编辑文件", "Edit": "正在编辑文件",
            "NotebookEdit": "正在编辑文件", "WebSearch": "正在查资料", "WebFetch": "正在查资料",
            "Task": "正在协调子任务", "Agent": "正在协调子任务", "AskUserQuestion": "正在准备提问"}
RECENT = 86400


def uuid_string(value):
    try:
        return str(UUID(value))
    except (ValueError, AttributeError, TypeError):
        return None


def timestamp(value):
    if isinstance(value, (int, float)):
        return value / 1000 if value > 1e11 else value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except (OverflowError, ValueError):
            pass
    return 0


def label(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 90 or not value.isprintable():
        return None
    return value.strip()


def normalized_usage(raw):
    if not isinstance(raw, dict):
        return None
    def number(field, table=raw):
        value = table.get(field)
        return value if type(value) is int and value >= 0 else None
    uncached, output = number("input_tokens"), number("output_tokens")
    read, write = number("cache_read_input_tokens"), number("cache_creation_input_tokens")
    details = raw.get("output_tokens_details")
    reasoning = number("thinking_tokens", details) if isinstance(details, dict) else None
    inclusive = None if uncached is None else uncached + (read or 0) + (write or 0)
    total = None if inclusive is None or output is None else inclusive + output
    if reasoning is not None and output is not None and reasoning > output:
        reasoning = None
    return dict(input=inclusive, cached=read, cacheWrite=write, output=output, reasoning=reasoning, total=total)


def totals(records):
    result = dict.fromkeys(FIELDS, 0)
    for record in records:
        counters = record.usage
        for field in FIELDS:
            value = counters.get(field) if counters else None
            if value is None:
                result[field] = None
            elif result[field] is not None:
                result[field] += value
    return result


class ResponseUsage:
    """Keep distinct native measurements, including their terminal marker, across transcript copies."""
    def __init__(self, first, samples):
        self.first = first
        self.samples = samples

    @classmethod
    def from_message(cls, stamp, message):
        value = normalized_usage(message.get("usage"))
        samples = {}
        if value is not None:
            fields = Measurement(**value)
            samples[(bool(message.get("stop_reason")), fields)] = stamp
        return cls(stamp, samples)

    @cached_property
    def usage(self):
        if not self.samples:
            return None
        if len(self.samples) == 1:
            _, fields = next(iter(self.samples))
            return fields._asdict()

        def rank(item):
            (terminal, fields), stamp = item
            total = fields.total
            # A finished response can revise its earlier estimate down. Without a
            # terminal marker, copies can replay an earlier stream block much later.
            return (total is not None, terminal, stamp if terminal else 0,
                    total if total is not None else -1, sum(n is not None for n in fields),
                    stamp, tuple(-1 if n is None else n for n in fields))

        ordered = sorted(self.samples.items(), key=rank, reverse=True)
        (_, fields), _ = ordered[0]
        selected = fields._asdict()
        for (_, other), _ in ordered[1:]:
            other = other._asdict()
            if selected["reasoning"] is None and selected["output"] is not None and other["output"] == selected["output"]:
                selected["reasoning"] = other["reasoning"]
            # Reuse cache details only when both snapshots agree on inclusive AND
            # uncached input. Never add details from a different input estimate.
            if selected["input"] is None or other["input"] != selected["input"]:
                continue
            cache_fields = ("cached", "cacheWrite")
            if sum(selected[k] or 0 for k in cache_fields) != sum(other[k] or 0 for k in cache_fields):
                continue
            if any(selected[k] is not None and other[k] is not None and selected[k] != other[k] for k in cache_fields):
                continue
            for k in cache_fields:
                if selected[k] is None and other[k] == 0:
                    selected[k] = 0
        return selected


def record_usage(records, key, reading):
    previous = records.get(key)
    if previous is not None:
        first = min(previous.first, reading.first)
        if first == previous.first and all(stamp <= previous.samples.get(sample, float("-inf"))
                                           for sample, stamp in reading.samples.items()):
            return False
        samples = previous.samples.copy()
        for sample, stamp in reading.samples.items():
            samples[sample] = max(stamp, samples.get(sample, stamp))
        reading = ResponseUsage(first, samples)
    records[key] = reading
    return True


def magpie_worker(cwd):
    # magpie's Claude subscription transport creates its own Claude transcripts.
    # They are gateway calls; whichever frontend initiated them owns the traffic.
    if not isinstance(cwd, str):
        return False
    p = Path(cwd)
    return p.name == f"magpie-claude-work-{os.getuid()}" and (
        p.parent.name == "T" and str(p).startswith(("/private/var/folders/", "/var/folders/"))
        or p.parent in (Path("/tmp"), Path("/private/tmp")))


class History:
    """Only per-response counters live here. Stream blocks and forked copies share one ID."""
    def __init__(self):
        self.records = {}
        self.buckets = defaultdict(dict)
        self.day_totals = {}
        self.reported = {}
        self.incomplete = set()

    def update(self, transcripts, rebuild):
        if rebuild:
            self.__init__()
        changed_days = set()
        for transcript in transcripts:
            keys = transcript.responses if rebuild else transcript.changed
            for key in keys:
                before = self.records.get(key)
                if not record_usage(self.records, key, transcript.responses[key]):
                    continue
                new = self.records[key]
                day = datetime.fromtimestamp(new.first).date()
                if before:
                    old_day = datetime.fromtimestamp(before.first).date()
                    if day != old_day:
                        del self.buckets[old_day][key]
                        changed_days.add(old_day)
                self.buckets[day][key] = new
                changed_days.add(day)
        for day in changed_days:
            rows = self.buckets[day].values()
            if not rows:
                self.day_totals.pop(day, None)
                self.reported.pop(day, None)
                self.incomplete.discard(day)
                continue
            self.day_totals[day] = totals(rows)
            if self.day_totals[day]["total"] is None:
                known = [r for r in rows if r.usage and r.usage["total"] is not None]
                self.reported[day] = totals(known) if known else None
                self.incomplete.add(day)
            else:
                self.reported[day] = self.day_totals[day]
                self.incomplete.discard(day)


class Transcript:
    def __init__(self, owner, primary):
        self.owner = owner
        self.primary = primary
        self.offset = 0
        self.version = None
        self.tail = None
        self.changed = set()
        self.responses = {}
        self.name = None
        self.project = "Claude Code"
        self.state = "stopped"
        self.activity = "会话已停止"
        self.stamp = 0
        self.worker = False

    def read(self, path):
        stat = path.stat()
        version = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
        self.changed.clear()
        if self.version == version:
            return False
        with path.open("rb") as stream:
            reset = self.version is not None and (version[:2] != self.version[:2]
                    or stat.st_size <= self.version[2])
            if not reset and self.offset:
                length = min(128, self.offset)
                stream.seek(self.offset - length)
                reset = hashlib.sha256(stream.read(length)).digest() != self.tail
            if reset:
                self.__init__(self.owner, self.primary)
            stream.seek(self.offset)
            for line in stream:
                if not line.endswith(b"\n"):
                    break
                self.offset += len(line)
                if not any(tag in line for tag in (b'"assistant"', b'"user"', b'"system"', b'"custom-title"')):
                    continue
                try:
                    row = json.loads(line)
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(row, dict):
                    self.ingest(row)

            if self.offset:
                length = min(128, self.offset)
                stream.seek(self.offset - length)
                self.tail = hashlib.sha256(stream.read(length)).digest()
            self.version = version
        return reset

    def ingest(self, row):
        if row.get("sessionId", row.get("session_id")) != self.owner:
            return
        self.worker = self.worker or magpie_worker(row.get("cwd"))
        if self.worker:
            return
        kind = row.get("type")
        if kind == "custom-title":
            self.name = label(row.get("customTitle")) or self.name
            return
        stamp = timestamp(row.get("timestamp"))
        if not stamp or kind not in ("user", "assistant", "system"):
            return
        if isinstance(row.get("cwd"), str):
            self.project = label(Path(row["cwd"]).name) or "Claude Code"
        msg = row.get("message")
        if kind == "assistant" and isinstance(msg, dict) and msg.get("model") != "<synthetic>":
            # Each streamed content block can repeat the exact same API usage.
            rid = msg.get("id") or row.get("requestId")
            if isinstance(rid, str) and rid and record_usage(self.responses, rid, ResponseUsage.from_message(stamp, msg)):
                self.changed.add(rid)
        if not self.primary or stamp < self.stamp:
            return
        if kind == "user" and isinstance(msg, dict):
            self.stamp = stamp
            content = msg.get("content")
            if isinstance(content, list):
                content = [b.get("text") for b in content if isinstance(b, dict) and b.get("type") == "text"]
            else:
                content = [content]
            if content in (["[Request interrupted by user]"], ["[Request interrupted by user for tool use]"]):
                self.state, self.activity = "stopped", "本轮已停止"
            else:
                self.state, self.activity = "running", "正在思考"
        elif kind == "system" and row.get("subtype") == "turn_duration":
            self.stamp = stamp
            self.state, self.activity = "completed", "本轮已完成"
        elif kind == "assistant" and isinstance(msg, dict):
            self.stamp = stamp
            if msg.get("model") == "<synthetic>" or row.get("isApiErrorMessage"):
                self.state, self.activity = "stopped", "本轮已停止"
                return
            if msg.get("stop_reason") in ("end_turn", "stop_sequence"):
                self.state, self.activity = "completed", "本轮已完成"
                return
            tools = [b.get("name") for b in (msg.get("content") or []) if isinstance(b, dict) and b.get("type") == "tool_use"]
            self.state = "running"
            self.activity = ACTIVITY.get(tools[-1], "正在使用工具") if tools else "正在思考"


@lru_cache(maxsize=128)
def process_start(pid, interval):
    # PIDs can be recycled after a crash or reboot. Claude stores the UTC ps start string.
    try:
        p = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "lstart="], capture_output=True,
                           timeout=1, text=True, env={"LC_ALL": "C", "TZ": "UTC"})
        return " ".join(p.stdout.split())
    except (OSError, subprocess.SubprocessError):
        return ""


def live_process(row):
    pid = row.get("pid")
    try:
        if type(pid) is not int or pid <= 0:
            return False
        os.kill(pid, 0)
        expected = row.get("procStart")
        return not expected or " ".join(expected.split()) == process_start(pid, int(time.monotonic() // 15))
    except (ProcessLookupError, PermissionError, OverflowError):
        return False


class ClaudeSource:
    def __init__(self, home=None):
        self.home = Path(home or os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude").expanduser()
        self.files = {}
        self.paths = []
        self.discovered = 0
        self.discovery_partial = False
        self.history = History()
        self.ledger_paths = set()
        self.owner_totals = {}
        self.previously_live = set()
        self.departed = {}

    def sessions(self, now):
        live = {}
        for path in (self.home / "sessions").glob("*.json"):
            try:
                row = json.loads(path.read_bytes())
                tid = uuid_string(row.get("sessionId"))
                if not tid or path.stem != str(row.get("pid")) or not live_process(row) or magpie_worker(row.get("cwd")):
                    continue
                if tid not in live or timestamp(row.get("updatedAt")) > timestamp(live[tid].get("updatedAt")):
                    live[tid] = row
            except (OSError, ValueError, TypeError, AttributeError):
                continue
        # Detached background jobs have their own explicit state. Old terminal/stale
        # records may remain for months and must not be advertised as new requests.
        for path in (self.home / "jobs").glob("*/state.json"):
            try:
                if path.stat().st_mtime < now - RECENT:
                    continue
                row = json.loads(path.read_bytes())
                tid = uuid_string(row.get("sessionId"))
                if not tid or tid in live or magpie_worker(row.get("cwd")):
                    continue
                if now - timestamp(row.get("updatedAt")) > RECENT:
                    continue
                if row.get("state") == "blocked" and row.get("needs"):
                    # Job metadata refreshes even while a single question is pending.
                    # The timeline stamps the transition, independently of that heartbeat.
                    timeline = path.with_name("timeline.jsonl")
                    if timeline.exists():
                        since = None
                        with timeline.open("rb") as stream:
                            for line in stream:
                                try:
                                    event = json.loads(line)
                                except (ValueError, UnicodeDecodeError):
                                    continue
                                if event.get("state") != "blocked":
                                    since = None
                                elif since is None:
                                    since = timestamp(event.get("at"))
                        if since:
                            row["statusUpdatedAt"] = since
                live[tid] = row
            except (OSError, ValueError, TypeError, AttributeError):
                continue
        return live

    def discover(self):
        root = self.home / "projects"
        paths = []
        self.discovery_partial = False

        def unreadable(error):
            self.discovery_partial = True

        for directory, _, names in os.walk(root, onerror=unreadable):
            for name in names:
                if not name.endswith(".jsonl"):
                    continue
                path = Path(directory) / name
                parts = path.relative_to(root).parts
                primary = len(parts) == 2
                if not primary and (len(parts) < 4 or parts[2] != "subagents"):
                    continue
                owner = uuid_string(path.stem if primary else parts[1])
                if owner:
                    paths.append((path, owner, primary))
        self.paths = paths
        selected = {p for p, _, _ in paths}
        self.files = {p: f for p, f in self.files.items() if p in selected}
        self.discovered = time.monotonic()

    def snapshot(self):
        now = time.time()
        today = datetime.fromtimestamp(now).date()
        if not self.home.is_dir():
            return {"tasks": [], "today": None, "periods": dict.fromkeys(WINDOWS),
                    "partialPeriods": list(WINDOWS), "status": "unavailable", "note": "未发现本机 Claude Code 数据"}
        live = self.sessions(now)
        for tid in self.previously_live - live.keys():
            self.departed[tid] = now
        self.previously_live = set(live)
        self.departed = {k: t for k, t in self.departed.items() if k not in live and now - t <= RECENT}
        if not self.discovered or time.monotonic() - self.discovered >= 3:
            self.discover()
        owners = defaultdict(list)
        usable = {}
        reset = False
        main = {}
        workers = set()
        incomplete = self.discovery_partial
        for path, owner, primary in self.paths:
            f = self.files.get(path)
            if f is None:
                self.files[path] = f = Transcript(owner, primary)
            try:
                reset |= f.read(path)
            except FileNotFoundError:
                continue
            except OSError:
                incomplete = True
                continue
            usable[path] = f
            if f.worker:
                workers.add(owner)
            if primary:
                main[owner] = f
        ledgers = {path: f for path, f in usable.items() if f.owner not in workers}
        paths = set(ledgers)
        # A removal, rewrite or a late gateway identification can retract a previously
        # indexed record. New files and ordinary appends only merge the affected IDs.
        rebuild = reset or not self.ledger_paths.issubset(paths)
        for path in paths - self.ledger_paths:
            ledgers[path].changed.update(ledgers[path].responses)
        self.history.update(ledgers.values(), rebuild)
        self.ledger_paths = paths
        if rebuild:
            self.owner_totals.clear()
        for f in ledgers.values():
            owners[f.owner].append(f)
            if f.changed:
                self.owner_totals.pop(f.owner, None)
        tasks = []
        for tid in (set(main) | set(live)) - workers:
            f = main.get(tid)
            row = live.get(tid, {})
            request = None
            state, activity = (f.state, f.activity) if f else ("running", "正在思考")
            stamp = f.stamp if f else 0
            project = (label(Path(row.get("cwd") or "").name) if row else None) or (f.project if f else "Claude Code")
            name = (label(row.get("name")) if row.get("nameSource") == "user" else None) or (f.name if f else None)
            if row:
                since = timestamp(row.get("statusUpdatedAt")) or timestamp(row.get("updatedAt")) or timestamp(row.get("startedAt"))
                stamp = max(stamp, since)
                native = row.get("status") or row.get("state")
                if native == "waiting" or native == "blocked" and row.get("needs"):
                    state = "waiting"
                    activity = "需要你确认" if row.get("waitingFor") == "permission prompt" else "需要你回应"
                    if row.get("waitingFor") == "input needed":
                        activity = "需要你回答"
                    key = f"{tid}:{since}:{activity}"
                    request = "claude-" + hashlib.sha256(key.encode()).hexdigest()[:24]
                    stamp = since
                elif native in ("busy", "running"):
                    if state != "running":
                        activity = "正在思考"
                    state = "running"
                elif native in ("idle", "done", "completed"):
                    state, activity = "completed", "等待下一轮"
                elif native in ("failed", "stopped", "blocked"):
                    state, activity = "stopped", "本轮已停止"
            elif state == "running" and stamp <= self.departed.get(tid, 0):
                state, activity = "stopped", "会话已结束"
            elif state == "running" and now - stamp > 30 * 60:
                state, activity = "stopped", "长时间没有新活动"
            if not stamp or now - stamp > RECENT and state not in ("running", "waiting"):
                continue
            if tid not in self.owner_totals:
                merged = {}
                for ledger in owners[tid]:
                    for key, reading in ledger.responses.items():
                        record_usage(merged, key, reading)
                self.owner_totals[tid] = totals(merged.values()) if merged else None
            tasks.append({"id": tid, "name": name, "project": project, "status": state,
                          "activity": activity, "requestId": request,
                          "tokens": self.owner_totals[tid],
                          "updatedAt": datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")})
        tasks.sort(key=lambda x: x["updatedAt"], reverse=True)
        periods = period_totals(self.history.reported, today)
        starts = period_starts(today)
        partial = [name for name, start in starts.items() if incomplete or any(
            day <= today and (start is None or day >= start) for day in self.history.incomplete)]
        if incomplete:
            # Paths that could not be opened have unknown billing dates. Keep measured
            # subtotals, but don't advertise an unobserved period as a known zero.
            for name, start in starts.items():
                if not any(day <= today and (start is None or day >= start) for day in self.history.reported):
                    periods[name] = None
        return {"tasks": tasks, "today": None if incomplete else self.history.day_totals.get(today, totals(())),
                "periods": periods, "partialPeriods": partial,
                "status": "partial" if incomplete else "ready",
                "note": "部分会话文件无法读取" if incomplete else "本机 Claude 会话，按模型响应去重，输入含缓存读写"}
