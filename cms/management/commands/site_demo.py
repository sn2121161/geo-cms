"""Loopback-only static rehearsal. Never runs a build from an HTTP request."""
import json
import mimetypes
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections
from django.template.loader import render_to_string

from cms.models import LawVersion, SiteState
from cms.laws import public_laws
from cms.contract import sha
from cms.site_config import DOMAIN, snapshot

ROOT = settings.BASE_DIR / ".local/showcase"


def build(version, laws):
    from cms.evidence import guard_disk
    guard_disk(ROOT)
    data = snapshot(version.config)
    target = ROOT / "src/data/geo/site.json"
    target.with_name("laws.json").write_text(json.dumps(laws, ensure_ascii=False))
    target.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2))
    env = {"PATH": os.environ["PATH"], "HOME": str(ROOT), "ASTRO_TELEMETRY_DISABLED": "1"}
    for args in (["npm", "run", "build"], ["npm", "run", "check:publish"],
                 [sys.executable, "scripts/verify-build.py"]):
        subprocess.run(args, cwd=ROOT, env=env, check=True, timeout=120)
    files = {}
    for path in (ROOT / "dist").rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        name = "/" + path.relative_to(ROOT / "dist").as_posix()
        payload = path.read_bytes()
        if name.endswith(".html"):
            payload = payload.replace(DOMAIN.encode(), b"http://localhost:8194/")
            payload = payload.replace(b"<head>", f'<head><meta name="demo-version" content="{version.pk}">'.encode())
        files[name] = payload
    return files


class DemoHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        port = self.server.server_port
        if self.headers.get("Host") not in {f"localhost:{port}", f"127.0.0.1:{port}"}:
            return self.send_error(400)
        name = urlsplit(self.path).path
        if name.endswith("/"):
            name += "index.html"
        payload = self.server.files.get(name)
        if payload is None:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'")
        self.send_header("Content-Type", mimetypes.guess_type(name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


class Command(BaseCommand):
    help = "仅从 .local/showcase 合成副本构建本机演练站，监听 8193 和 8194"

    def handle(self, **options):
        if not settings.LOCAL or not (ROOT / ".synthetic").is_file():
            raise CommandError("请先准备合成演练副本")
        with ThreadingHTTPServer(("127.0.0.1", 8193), DemoHandler) as site, \
                ThreadingHTTPServer(("127.0.0.1", 8194), DemoHandler) as tools:
            site.files = {}
            tools.files = {f"/{key}/index.html": render_to_string("demo_tool.html", {"key": key}).encode()
                           for key in ("check", "record")}
            for server in (site, tools):
                threading.Thread(target=server.serve_forever, daemon=True).start()
            status = ROOT.parent / "site-status.json"
            def report(phase):
                tmp = status.with_suffix(".tmp")
                tmp.write_text(json.dumps({"version": last, "phase": phase}))
                tmp.replace(status)
            last = None
            fingerprint = None
            while True:
                close_old_connections()
                state = SiteState.objects.select_related("preview").filter(pk=1).first()
                current = sha(list(LawVersion.objects.filter(
                    law__deleted_at=None, decision="已批准"
                ).order_by("pk").values_list("pk", "links__article__simulated_live_id")))
                if state and state.preview_id and (state.preview_id != last or current != fingerprint):
                    fingerprint = current
                    last = state.preview_id
                    report("构建中")
                    try:
                        site.files = build(state.preview, public_laws())
                        report("已就绪")
                        self.stdout.write(f"已应用演练版 #{last}", ending="\n")
                    except (ValueError, OSError, subprocess.SubprocessError) as error:
                        report("构建失败")
                        self.stderr.write(f"构建失败，保留上一份成功快照：{error}")
                time.sleep(2)
