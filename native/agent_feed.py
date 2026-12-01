"""Merge independent local agent ledgers without counting an upstream gateway a second time."""
from datetime import datetime
import importlib
import threading
import time

from periods import WINDOWS, period_starts, totals

AGENTS = {"codex": "Codex", "claude": "Claude Code", "grok": "Grok Build", "agy": "Antigravity"}
ADAPTERS = {"claude": ("claude_source", "ClaudeSource"), "grok": ("grok_source", "GrokSource"),
            "agy": ("agy_source", "AgySource")}


def combine(codex, readings, now=None):
    now = now or datetime.now().astimezone()
    source_states = dict(readings)
    if codex is not None:
        usage = codex["usage"]
        source_states["codex"] = {**usage, "status": "ready", "tasks": codex["tasks"], "note": "Codex 会话用量记录"}
    tasks, agents = [], []
    for key, label in AGENTS.items():
        reading = source_states.get(key) or {"status": "unavailable", "note": "暂未取得来源数据"}
        for row in reading.get("tasks", ()):
            # Keep stable v1 Codex keys so previously seen requests never ring again.
            task_id = row["id"] if key == "codex" else key + ":" + str(row["id"])
            tasks.append({**row, "id": task_id, "agent": key})
        windows = {"day": reading.get("today"), **(reading.get("periods") or {})}
        partial = set(reading.get("partialPeriods") or ())
        if reading["status"] == "unavailable":
            partial.update(WINDOWS)
        elif reading["status"] == "partial" and "partialPeriods" not in reading:
            partial.update(WINDOWS)
        for window in WINDOWS:
            if (windows.get(window) or {}).get("total") is None:
                partial.add(window)
        agents.append({"id": key, "label": label, "status": reading["status"],
                       "note": reading.get("note", ""), "today": windows.get("day"),
                       "periods": windows, "partialPeriods": [w for w in WINDOWS if w in partial]})
    accumulated = {w: totals([a["periods"].get(w) for a in agents]) for w in WINDOWS}
    incomplete = [w for w in WINDOWS if any(w in a["partialPeriods"] for a in agents)]
    starts = period_starts(now)
    day = starts["day"]
    labels = {"day": day.strftime("%Y/%m/%d"), "all": "本机留存记录"}
    for window in ("week", "month"):
        start = starts[window]
        labels[window] = start.strftime("%m/%d") + " – " + day.strftime("%m/%d")
    return {"schema": 2, "updatedAt": now.isoformat(), "tasks": tasks, "agents": agents,
            "usage": {"today": accumulated["day"], "timezone": now.tzname(),
                      "partial": "day" in incomplete, "periods": accumulated,
                      "rangeLabels": labels, "partialPeriods": incomplete}}


class AgentReaders:
    def __init__(self):
        self.readings = {}
        self.lock = threading.Lock()

    def start(self):
        for key in ADAPTERS:
            threading.Thread(target=self.observe, args=(key,), name=key + "-reader", daemon=True).start()

    def observe(self, key):
        adapter = None
        failing = False
        while True:
            try:
                day = datetime.now().date()
                if adapter is None:
                    module, cls = ADAPTERS[key]
                    adapter = getattr(importlib.import_module(module), cls)()
                snapshot = adapter.snapshot()
                if not isinstance(snapshot, dict) or snapshot.get("status") not in ("ready", "partial", "unavailable"):
                    raise ValueError("Invalid reader result")
                with self.lock:
                    self.readings[key] = day, time.monotonic(), snapshot
                failing = False
            except Exception as exc:
                with self.lock:
                    self.readings.pop(key, None)
                if not failing:
                    print(f"{key} reader: {type(exc).__name__}", flush=True)
                failing = True
                adapter = None
            time.sleep(5 if failing else 2)

    def current(self):
        now, day = time.monotonic(), datetime.now().date()
        with self.lock:
            return {k: value for k, (date, instant, value) in self.readings.items()
                    if day == date and now - instant < 45}
