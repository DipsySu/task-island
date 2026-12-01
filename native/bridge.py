"""Serve Codex activity to the paired Mac over its private Tailscale link."""
import argparse
from datetime import date
import hmac
import ipaddress
import json
import os
import selectors
import subprocess
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from collector import Collector
from agent_feed import AgentReaders, combine


class State:
    def __init__(self, config):
        self.config = config
        self.agents = AgentReaders()
        self.lock = threading.Lock()
        self.last_snapshot = None
        self.last_success = 0.0
        self.snapshot_date = None
        self.identity_valid_until = 0.0
        self.identity_lock = threading.Lock()
        self.last_air_read = 0.0
        self.last_pair_log = None

    def collect(self):
        source = None
        failing = False
        while True:
            try:
                if source is None:
                    source = Collector()
                local_day = date.today()
                snapshot = source.snapshot()
                failing = False
                with self.lock:
                    self.last_snapshot = snapshot
                    self.snapshot_date = local_day
                    self.last_success = time.monotonic()
            except Exception as error:
                if not failing:
                    print("Collection failed:", type(error).__name__, flush=True)
                failing = True
                source = None
            time.sleep(3 if failing else 1)

    def snapshot(self):
        with self.lock:
            if self.snapshot_date == date.today() and time.monotonic() - self.last_success < 15:
                return self.last_snapshot
        return None

    def peer(self, address):
        if address == "127.0.0.1":
            return "local"
        if address != self.config.get("airIP"):
            return None
        with self.identity_lock:
            if time.monotonic() >= self.identity_valid_until:
                try:
                    result = subprocess.run([self.config["tailscale"], "whois", "--json", address],
                                            capture_output=True, check=True, timeout=3)
                    stable_id = json.loads(result.stdout)["Node"]["StableID"]
                except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                    return None
                if stable_id != self.config["airNodeID"]:
                    return None
                self.identity_valid_until = time.monotonic() + 30
        return "air"


class Handler(BaseHTTPRequestHandler):
    server_version = "TaskIsland"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def log_message(self, *args):
        pass

    def reply(self, status, obj):
        if self.command == "POST" and self.path == "/v1/pair":
            state = self.server.state
            # Keep a status transition only. Never log request or response bodies.
            outcome = (self.client_address[0], status)
            if outcome != state.last_pair_log:
                state.last_pair_log = outcome
                print(f"Pair request from {outcome[0]} returned {status}", flush=True)
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass

    def dispatch(self):
        state = self.server.state
        config = state.config
        addr, port = self.server.server_address
        if self.headers.get("Host") != f"{addr}:{port}" or self.headers.get("Origin"):
            return self.reply(403, {"error": "origin"})
        peer = state.peer(self.client_address[0])
        if not peer:
            return self.reply(403, {"error": "peer"})
        token = config["tokens"][peer]
        if self.command == "POST" and self.path == "/v1/pair":
            if peer != "air":
                return self.reply(403, {"error": "peer"})
            return self.reply(200, {"url": f"http://{addr}:{port}/v1/state", "token": token})
        expected = ("Bearer " + token).encode()
        if not hmac.compare_digest(self.headers.get("Authorization", "").encode(), expected):
            return self.reply(401, {"error": "authentication"})
        snapshot = state.snapshot()
        if self.command == "GET" and self.path == "/v1/state" and self.headers.get("X-TaskIsland-Schema") == "2":
            agent_readings = state.agents.current()
            if snapshot is not None or agent_readings:
                if peer == "air" and not getattr(state, "air_v2", False):
                    state.air_v2 = True
                    print("Paired Air fetched schema 2", flush=True)
                return self.reply(200, combine(snapshot, agent_readings))
        if snapshot is None:
            return self.reply(503, {"error": "source unavailable"})
        if self.command == "GET" and self.path == "/v1/state":
            if peer == "air" and time.monotonic() - state.last_air_read > 3600:
                state.last_air_read = time.monotonic()
                print("Paired Air fetched a live snapshot", flush=True)
            return self.reply(200, snapshot)
        if self.command != "POST" or self.path != "/v1/open":
            return self.reply(404, {"error": "not found"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 512:
                raise ValueError("invalid length")
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError("incomplete request")
            thread_id = str(uuid.UUID(json.loads(body)["id"]))
        except (ValueError, KeyError, AttributeError, TypeError, UnicodeDecodeError, OSError):
            return self.reply(400, {"error": "invalid id"})
        task = next((task for task in snapshot["tasks"] if task["id"] == thread_id), None)
        if task is None:
            return self.reply(404, {"error": "unknown thread"})
        try:
            destination = str(uuid.UUID(task.get("openThreadId") or thread_id))
            subprocess.run(["/usr/bin/open", "-b", "com.openai.codex", f"codex://threads/{destination}"],
                           capture_output=True, check=True, timeout=5)
        except (OSError, ValueError, subprocess.SubprocessError):
            return self.reply(503, {"error": "Codex unavailable"})
        print(f"Opened requested Codex chat for {peer} ({thread_id[:8]})", flush=True)
        return self.reply(200, {"ok": True})

    do_GET = dispatch
    do_POST = dispatch


def bind_hosts(config):
    hosts = ["127.0.0.1"]
    if "sourceIP" in config or "airIP" in config:
        tailnet = ipaddress.ip_network("100.64.0.0/10")
        if any(ipaddress.ip_address(config[k]) not in tailnet for k in ("sourceIP", "airIP")):
            raise ValueError("Configure the Tailscale IPv4 addresses of the two Macs")
        hosts.append(config["sourceIP"])
    return hosts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    config = json.loads(args.config.read_text())
    state = State(config)
    servers = []
    for host in bind_hosts(config):
        server = ThreadingHTTPServer((host, config["port"]), Handler)
        server.state = state
        servers.append(server)
    state.agents.start()
    threading.Thread(target=state.collect, daemon=True).start()
    with selectors.DefaultSelector() as ready:
        for server in servers:
            ready.register(server, selectors.EVENT_READ)
        while True:
            for key, _ in ready.select():
                key.fileobj.handle_request()


if __name__ == "__main__":
    main()
