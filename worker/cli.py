import argparse
import fcntl
import getpass
import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from contextlib import suppress
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from .isolate import TOOLS, available, run, server_ready
from .storage import BACKUPS, ROOT, keychain, private, receive, verify


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class API:
    def __init__(self, base, token=""):
        url = urllib.parse.urlsplit(base)
        if (not url.hostname or url.username or url.password or url.query or url.fragment or url.path
                or not (url.scheme == "https" or url.scheme == "http" and url.hostname == "127.0.0.1")):
            raise ValueError("仅支持 HTTPS 或本机回环地址")
        self.base, self.token = base, token
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def __call__(self, route, data=None, stream=False):
        headers = {"Content-Type": "application/json", "Idempotency-Key": uuid.uuid4().hex}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request(self.base + "/api/v1/" + route,
                                     None if stream else json.dumps(data or {}).encode(), headers)
        answer = self.opener.open(req, timeout=30)
        if stream:
            return answer
        with answer:
            return json.loads(answer.read() or b"null")


def execute(api, task, server):
    base, lease = f"jobs/{task['id']}/", task["lease"]
    with ThreadPoolExecutor(1) as pool:
        stage = pool.submit(run, task, server)
        while not stage.done():
            try:
                stage.result(timeout=15)
            except TimeoutError:
                api(base + "heartbeat", dict(lease=lease, progress=10))
            except Exception:
                break
        result = dict(ok=False) if stage.exception() else stage.result()
        api(base + "result", dict(result, lease=lease))


def ready(api):
    private(BACKUPS)
    return api("backups/ready", dict(free=shutil.disk_usage(BACKUPS).free))


def loop(api, tools, server, stop, receiver=False):
    delay = 5
    while not stop.is_set():
        try:
            if receiver:
                item = ready(api)
                if item["request"]:
                    print(receive(api, item["request"], item["estimate"]))
                    return
            elif not server or server_ready():
                task = api("jobs/claim", dict(tools=tools))
                if task:
                    execute(api, task, server)
                    continue
            delay = 10
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise
            delay = 60 if exc.code == 429 else min(delay * 2, 120)
            print("请求未完成", exc.code, flush=True)
        except OSError:
            delay = min(delay * 2, 120)
            print("连接中断，稍后重连", flush=True)
        stop.wait(delay)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(prog="geo-worker")
    parser.add_argument("command", choices=["login", "doctor", "start", "status", "stop", "receive", "backup", "verify"])
    parser.add_argument("--url", default="http://127.0.0.1:8186")
    parser.add_argument("--tools", nargs="+", choices=TOOLS, default=["demo"])
    parser.add_argument("--backup", action="store_true", help="使用独立的备份身份")
    parser.add_argument("--codex-request", action="store_true", help="仅用于本人明确提出的单次备份")
    parser.add_argument("--file")
    opts = parser.parse_args()
    cmd, server = opts.command, sys.platform == "linux"
    if cmd == "verify":
        print(verify(opts.file))
        return
    backup = opts.backup or cmd in ("backup", "receive")
    if server and backup:
        raise ValueError("仅 Mac 接收")
    api = API(opts.url)
    account = opts.url + ("/backup" if backup else "/ai")
    kind = "backup" if backup else "server" if server else "mac"
    credential = Path.home() / ".geo-worker-token"
    if cmd == "login":
        if server and credential.exists():
            raise ValueError("请先妥善移出旧凭据")
        result = api("pair", {"code": getpass.getpass("一次性配对码 " )})
        if result["kind"] != kind:
            raise ValueError("用途不符，请轮换后重新配对")
        if server:
            with credential.open("x") as f:
                f.write(result["token"])
        else:
            keychain(account, result["token"])
        print("配对成功")
        return
    if not server:
        private(ROOT)
    if cmd == "stop":
        if server:
            sys.exit("请向服务器前台进程发送 SIGTERM")
        (ROOT / (kind + ".stop")).touch()
        print("已请求停止，当前步骤完成后退出")
        return
    if cmd == "doctor":
        for tool in TOOLS[1:]:
            print(tool, shutil.which(tool) or "未找到", "· 模型未验证")
        if not server:
            print("隔离测试", run(dict(stage=dict(role="核查", seconds=10, tool="demo"),
                                  context=dict(body="", meta=dict(title="演练")), rules=""))["ok"])
        else:
            print("内存与容器工具", server_ready())
    if server and (credential.is_symlink() or credential.stat().st_mode & 0o077):
        raise ValueError("请检查凭据权限")
    api.token = credential.read_text().strip() if server else keychain(account)
    status = api("status")
    if status["kind"] != kind:
        raise ValueError("用途不符")
    if cmd in ("doctor", "status"):
        print(status)
        return
    if cmd == "backup":
        private(BACKUPS)
        estimate = api("backups/estimate")["estimate"]
        free = shutil.disk_usage(BACKUPS).free
        print("全库含身份、法规、流程与发布数据，以及原图、衍生图。未额外加密。")
        print(BACKUPS, "预计上限", estimate, "可用", free, "字节")
        if free < estimate or input("输入 BACKUP 确认本次备份 ") != "BACKUP":
            return
        ready(api)
        item = api("backups", dict(estimate=estimate, confirmed=True,
                                   origin="Codex" if opts.codex_request else "Mac"))
        try:
            print(receive(api, item["id"], estimate))
        finally:
            with suppress(OSError):
                api("offline")
        return
    if backup != (cmd == "receive"):
        raise ValueError("请使用 receive")
    if not backup and not all(available(t, server) for t in opts.tools):
        sys.exit("未找到受信任的隔离适配器或资源不足，未领取任务")
    if not server and not backup:
        run(dict(stage=dict(role="核查", seconds=10, tool="demo"),
                 context=dict(body="", meta=dict(title="演练")), rules=""))
    if any(t != "demo" for t in opts.tools) and input("确认已核对工具、费用和限额，输入 ENABLE ") != "ENABLE":
        return
    stop = Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    if server:
        loop(api, opts.tools, True, stop)
        return
    flag = ROOT / (kind + ".stop")
    with (ROOT / (kind + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        flag.unlink(missing_ok=True)

        class Control:
            def is_set(self):
                return stop.is_set() or flag.exists()

            def wait(self, seconds):
                for _ in range(seconds):
                    if self.is_set():
                        break
                    stop.wait(1)
        try:
            loop(api, opts.tools, False, Control(), backup)
        finally:
            with suppress(OSError):
                api("offline")


def entry():
    try:
        main()
    except urllib.error.HTTPError as exc:
        sys.exit(f"请求失败 HTTP {exc.code}，请核对配对、权限或任务状态")
    except (Exception, KeyboardInterrupt) as exc:
        sys.exit(f"未完成（{type(exc).__name__}），请检查连接、隔离能力与授权")
