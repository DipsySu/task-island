"""Install the per-user Task Island activity service on the source Mac."""
import argparse
import ipaddress
import json
import os
import plistlib
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BASE = Path.home() / "Library/Application Support/TaskIsland"
LABEL = "local.task-island.source"
TS = shutil.which("tailscale")
SRC = Path(__file__).resolve().parent


def private_file(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
    os.replace(f.name, path)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--air-ip", help="pair a receiver by its Tailscale IPv4 address")
    p.add_argument("--port", type=int, help="source port (default 47653 on a new installation)")
    args = p.parse_args()
    server_file = BASE / "bridge.json"
    server = json.loads(server_file.read_text()) if server_file.exists() else {}
    port = args.port if args.port is not None else server.get("port", 47653)
    if not 1 <= port <= 65535:
        p.error("port must be between 1 and 65535")
    tokens = server.setdefault("tokens", {})
    if not tokens.get("local"):
        tokens["local"] = secrets.token_urlsafe(32)
    if args.air_ip:
        if not TS:
            p.error("Tailscale CLI is required for a remote receiver")
        tailnet = ipaddress.ip_network("100.64.0.0/10")
        try:
            air_ip = ipaddress.IPv4Address(args.air_ip)
        except ValueError:
            p.error("Specify the receiver's Tailscale IPv4 address")
        if air_ip not in tailnet:
            p.error("Specify the receiver's Tailscale IPv4 address")
        air_ip = str(air_ip)
        air = json.loads(subprocess.check_output([TS, "whois", "--json", air_ip]))["Node"]
        source_ip = subprocess.check_output([TS, "ip", "-4"], text=True).strip()
        if ipaddress.ip_address(source_ip) not in tailnet or source_ip == air_ip:
            p.error("Source and receiver need distinct Tailscale IPv4 addresses")
        identity = air["StableID"]
        if identity != server.get("airNodeID") or not tokens.get("air"):
            tokens["air"] = secrets.token_urlsafe(32)
        server.update(sourceIP=source_ip, airIP=air_ip, airNodeID=identity, tailscale=TS)
    server["port"] = port
    BASE.mkdir(mode=0o700, parents=True, exist_ok=True)
    service = BASE / "service"
    service.mkdir(mode=0o700, exist_ok=True)
    files = ["bridge.py", "collector.py", "agent_feed.py", "periods.py", "claude_source.py", "grok_source.py", "agy_source.py"]
    if (SRC / "attention.py").is_file():
        files.append("attention.py")
    for name in files:
        if not (SRC / name).is_file():
            raise RuntimeError(f"Missing source component {name}")
    for name in files:
        private_file(service / name, (SRC / name).read_bytes())
    private_file(server_file, json.dumps(server).encode())
    local = {"url": f"http://127.0.0.1:{port}/v1/state", "token": tokens["local"]}
    private_file(BASE / "connection.json", json.dumps(local).encode())
    agent_dir = Path.home() / "Library/LaunchAgents"
    agent_dir.mkdir(parents=True, exist_ok=True)
    plist = agent_dir / (LABEL + ".plist")
    job = {"Label": LABEL, "ProgramArguments": [sys.executable, "-u", str(service / "bridge.py"),
                                               str(server_file)],
           "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 5,
           "StandardErrorPath": str(BASE / "source.log"),
           "StandardOutPath": str(BASE / "source.log"), "Umask": 0o077}
    plist_data = plistlib.dumps(job)
    same_job = plist.exists() and plist.read_bytes() == plist_data
    domain = f"gui/{os.getuid()}"
    target = f"{domain}/{LABEL}"
    loaded = subprocess.run(["launchctl", "print", target], capture_output=True).returncode == 0
    if loaded and same_job:
        subprocess.run(["launchctl", "kickstart", "-k", target], check=True)
    else:
        if loaded:
            subprocess.run(["launchctl", "bootout", target], check=True)
        private_file(plist, plist_data)
        # launchd may still be releasing an old label just after a successful bootout.
        for attempt in range(8):
            boot = subprocess.run(["launchctl", "bootstrap", domain, str(plist)], capture_output=True)
            if boot.returncode == 0:
                break
            if attempt == 7:
                raise RuntimeError(boot.stderr.decode().strip())
            time.sleep(.3)
    print(f"Installed {LABEL} on port {port}")


if __name__ == "__main__":
    main()
