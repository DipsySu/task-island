#!/usr/bin/python3
"""在 Mac mini 的独立邮局里切换演示时间，查看 Codex 待确认和 Claude 读文件。"""

import argparse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import plistlib
import secrets
import signal
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic


APP_ID = "local.prototype.task-island"
DEMO_ID = APP_ID + ".attention-preview"
APP = Path(__file__).resolve().with_name("TaskIsland.app")
if not APP.is_dir():
    APP = Path.home() / "Applications/任务岛.app"


def simulated_feed(waiting, stamp, request_id):
    claude = dict(id="demo-claude", agent="claude", project="夜班邮局",
                  name="演示 · 整理项目记录", status="running", activity="正在读取文件",
                  updatedAt=stamp.isoformat())
    codex = dict(id="demo-codex", agent="codex", project="夜班邮局",
                 name="演示 · 校对工作报告", status="waiting", activity="需要你确认",
                 updatedAt=stamp.isoformat(), requestId=request_id)
    sources = [("codex", "Codex", 820000), ("claude", "Claude Code", 420000),
               ("grok", "Grok Build", 0), ("agy", "Antigravity", 0)]
    agents = [dict(id=key, label=label, status="ready", note="演示数据",
                   today={"total": total}) for key, label, total in sources]
    return dict(schema=2, tasks=[codex, claude] if waiting else [claude], agents=agents,
                usage=dict(today={"total": sum(row[2] for row in sources)}, timezone=stamp.tzname(),
                           rangeLabels={"day": stamp.strftime("%Y/%m/%d")}))


def run(trigger_file, time_mode):
    if not APP.is_dir():
        raise SystemExit("请先运行同目录的 build.sh 构建任务岛，再启动演示。")
    sound = subprocess.run(["/usr/bin/defaults", "read", APP_ID, "soundOn"],
                           capture_output=True, text=True)
    sound_on = sound.returncode != 0 or sound.stdout.strip().lower() in ("1", "yes", "true")
    token = secrets.token_urlsafe(24)
    request_id = secrets.token_hex(12)
    first_poll = None
    requested = None
    stamp = datetime.now().astimezone()
    stop = False

    def cancel(*_):
        nonlocal stop
        stop = True

    for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, cancel)

    class Fixture(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            nonlocal first_poll, requested
            if self.path != "/v1/state" or self.headers.get("Authorization") != "Bearer " + token:
                self.send_error(404)
                return
            now = monotonic()
            if first_poll is None:
                first_poll = now
                print("Claude 正在读取文件。", flush=True)
            elif requested is None and (trigger_file.exists() if trigger_file else now - first_poll >= 3):
                requested = now
                print("Codex 发出新的确认请求，Claude 继续读取文件。", flush=True)
            body = json.dumps(simulated_feed(requested is not None, stamp, request_id)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(APP)], check=True)
    with TemporaryDirectory(prefix="taskisland-demo-") as tmp, HTTPServer(("127.0.0.1", 0), Fixture) as server:
        server.timeout = 0.3
        root = Path(tmp).resolve()
        demo = root / "任务岛提醒演示.app"
        subprocess.run(["/usr/bin/ditto", str(APP), str(demo)], check=True)
        infofile = demo / "Contents/Info.plist"
        info = plistlib.loads(infofile.read_bytes())
        if info["CFBundleIdentifier"] != APP_ID:
            raise ValueError("安装位置中的应用标识与任务岛不一致")
        info.update(CFBundleIdentifier=DEMO_ID, CFBundleDisplayName="任务岛提醒演示", CFBundleName="任务岛提醒演示")
        infofile.write_bytes(plistlib.dumps(info))
        hint = demo / "Contents/Resources/source.json"
        if hint.is_file():
            hint.unlink()
        subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", str(demo)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        home = root / "preview-home"
        config = home / "Library/Application Support/TaskIsland/connection.json"
        config.parent.mkdir(parents=True, mode=0o700)
        url = "http://127.0.0.1:{}/v1/state".format(server.server_port)
        config.write_text(json.dumps({"url": url, "token": token}), encoding="utf-8")
        config.chmod(0o600)
        env = dict(os.environ, CFFIXED_USER_HOME=str(home), TASKISLAND_PREVIEW_CLOCK=time_mode)
        # UserDefaults parses property lists in its argument domain. Plain YES/NO
        # are strings here; the native controller explicitly casts these keys to Bool.
        args = [str(demo / "Contents/MacOS" / info["CFBundleExecutable"]),
                "-preferNotch", plistlib.dumps(False).decode(),
                "-soundOn", plistlib.dumps(sound_on).decode()]
        proc = subprocess.Popen(args, env=env)
        try:
            print("演示应用：" + str(demo), flush=True)
            print("展开邮局后，可切换本机、日间、黄昏和夜间，或点「播放」看完整过渡。", flush=True)
            if trigger_file:
                print("此轮自动演示将在请求出现两分钟后结束。", flush=True)
            else:
                print("点时间栏右侧的 ⊗ 或在终端按 Control-C 可结束演示。", flush=True)
            launch = monotonic()
            while not stop and proc.poll() is None:
                elapsed = monotonic() - launch
                if first_poll is None and elapsed > 35:
                    raise RuntimeError("演示应用没有连上本地模拟数据源")
                if requested is None and elapsed > 300:
                    raise RuntimeError("等待演示触发文件超时")
                if trigger_file and requested is not None and monotonic() - requested >= 120:
                    break
                server.handle_request()
            if proc.returncode and not stop:
                raise RuntimeError("演示应用提前退出，状态码 " + str(proc.returncode))
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
    print("演示已结束。", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trigger-file", type=Path, help="首次轮询后，在此文件出现时发出模拟请求")
    parser.add_argument("--time", choices=("live", "day", "dusk", "night", "play"), default="live",
                        help="启动时使用本机、日间、黄昏、夜间或黄昏播放模式")
    options = parser.parse_args()
    run(options.trigger_file, options.time)
