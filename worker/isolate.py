import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

TOOLS = ("demo", "codex", "agy", "zcode")


def server_ready():
    info = Path("/proc/meminfo")
    if not info.exists() or not shutil.which("docker"):
        return False
    return any(line.startswith("MemAvailable:") and int(line.split()[1]) >= 1048576
               for line in info.read_text().splitlines())


def available(tool, server):
    if tool not in TOOLS:
        return False
    if server:
        return server_ready() and subprocess.run(
            ["docker", "image", "inspect", "geo-step-" + tool + ":local"],
            capture_output=True, timeout=8).returncode == 0
    if sys.platform != "darwin":
        return False
    if tool == "demo":
        return True
    path = Path("/Library/Application Support/geo-worker") / (tool + ".py")
    return (path.is_file() and not path.is_symlink() and not path.stat().st_uid
            and not path.stat().st_mode & 0o022)


def run(task, server=False):
    stage = task["stage"]
    tool = stage["tool"]
    if tool not in TOOLS:
        raise ValueError("未知工具")
    payload = {k: task[k] for k in ("stage", "context", "rules")}
    with tempfile.TemporaryDirectory() as work, tempfile.TemporaryFile() as output:
        if server:
            if not server_ready():
                raise ValueError("资源或隔离不足")
            name = "geo-step-" + uuid.uuid4().hex
            cmd = ["docker", "run", "--rm", "--pull=never", "--name", name, "--network=none", "--read-only",
                   "--tmpfs", "/work:rw,nosuid,nodev,noexec,size=32m", "--workdir=/work", "--user=65534:65534",
                   "--cpus=1", "--memory=512m", "--memory-swap=512m", "--pids-limit=32", "--cap-drop=ALL",
                   "--security-opt=no-new-privileges", "--log-driver=none", "-i", "geo-step-" + tool + ":local"]
        else:
            if sys.platform != "darwin":
                raise ValueError("需要 Mac 隔离环境")
            # Only reviewed standalone adapters can run in this profile. No home, credentials or network.
            script = Path(__file__).with_name("runner.py").resolve() if tool == "demo" else Path(
                "/Library/Application Support/geo-worker") / (tool + ".py")
            if tool != "demo" and (script.is_symlink() or script.stat().st_uid or script.stat().st_mode & 0o022):
                raise ValueError("未安装受信任的适配器")
            cmd = [sys.executable, "-I", "-S", "-B", str(Path(__file__).with_name("guard.py").resolve()),
                   str(script), str(Path(work).resolve())]
        try:
            subprocess.run(cmd, input=json.dumps(payload).encode(), stdout=output, stderr=subprocess.DEVNULL,
                           cwd=work, env={"PATH": os.environ["PATH"], "HOME": work, "TMPDIR": work},
                           check=True, timeout=stage["seconds"])
            output.seek(0)
            result = json.loads(output.read(262145))
            if not isinstance(result, dict) or not set(result) <= {"ok", "text", "tokens", "cents"}:
                raise ValueError("工具输出无效")
            return result
        except subprocess.TimeoutExpired:
            if server:
                subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=10)
            raise
