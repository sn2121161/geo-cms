"""One-shot, manually authorized streams. No backup file on the web host."""
import hashlib
import json
import os
import subprocess
import zipfile
from datetime import timedelta
from pathlib import Path

import django
from django.conf import settings
from django.db import transaction, connection
from django.utils import timezone

from .contract import sha
from .models import Asset, Event, Transfer, Worker

ACTIVE = ("待领取", "传输", "待校验")
CHUNK = 65536


def expire():
    Transfer.objects.filter(state__in=ACTIVE, until__lte=timezone.now()).update(state="中断或过期")


def files():
    root = Path(settings.MEDIA_ROOT).resolve()
    for pair in Asset.objects.values_list("original", "image").iterator():
        for name in pair:
            if name:
                path = (root / name).resolve()
                if not path.is_relative_to(root) or path.relative_to(root).as_posix() != name:
                    raise ValueError("媒体路径无效")
                yield name, path


def estimate():
    with connection.cursor() as cur:
        if connection.vendor == "sqlite":
            size = cur.execute("pragma page_count").fetchone()[0] * cur.execute("pragma page_size").fetchone()[0]
        else:
            cur.execute("select pg_database_size(current_database())")
            size = cur.fetchone()[0]
    total = size * 3 + sum(p.stat().st_size + 1024 for _, p in files())
    return ((total >> 23) + 2) << 23


def request_copy(worker, origin, key, expected):
    previous = Transfer.objects.filter(key=sha([worker.pk, key])).first()
    if previous:
        if previous.origin != origin or expected != previous.estimate:
            raise ValueError("确认内容已变化")
        return previous
    expire()
    now = timezone.now()
    size = estimate()
    if (worker.kind != "backup" or not worker.digest or worker.revoked or not worker.seen
            or worker.seen < now - timedelta(seconds=45) or not worker.destination
            or worker.free < size or type(expected) != int or not size <= expected <= worker.free
            or Transfer.objects.filter(state__in=ACTIVE).exists()):
        raise ValueError("未执行。请检查接收端、可用空间及进行中的请求，刷新估算后重新确认")
    item = Transfer.objects.create(worker=worker, estimate=expected, origin=origin,
                                   key=sha([worker.pk, key]), until=now + timedelta(seconds=90))
    Event.objects.create(action=f"{origin} 手动备份 {item.pk} 设备 {worker.pk}")
    return item


class Sink:
    def __init__(self):
        self.parts = []

    def write(self, data):
        self.parts.append(bytes(data))
        return len(data)

    def flush(self):
        pass

    def drain(self):
        while self.parts:
            yield self.parts.pop(0)


def database():
    if connection.vendor == "sqlite":
        for line in connection.connection.iterdump():
            yield (line + "\n").encode()
        return
    config = connection.settings_dict
    with connection.cursor() as cur:
        cur.execute("SELECT pg_export_snapshot()")
        snapshot = cur.fetchone()[0]
    with subprocess.Popen(["pg_dump", "-Fc", "--no-owner", "--no-acl", "--no-password",
                           "--snapshot", snapshot, "-h", config["HOST"], "-U", config["USER"], config["NAME"]],
                          env={"PATH": os.defpath, "PGPASSWORD": config["PASSWORD"]},
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            yield from iter(lambda: proc.stdout.read(CHUNK), b"")
            if proc.wait():
                raise OSError("数据库导出失败")
        finally:
            if proc.poll() is None:
                proc.kill()


def archive(item):
    sink, manifest = Sink(), {}

    def add(name, chunks):
        digest, size = hashlib.sha256(), 0
        with z.open(name, "w", force_zip64=True) as member:
            for chunk in chunks:
                digest.update(chunk)
                size += len(chunk)
                member.write(chunk)
                yield from sink.drain()
        manifest[name] = [size, digest.hexdigest()]
        yield from sink.drain()

    with transaction.atomic(), zipfile.ZipFile(sink, "w") as z:
        if connection.vendor == "postgresql":
            with connection.cursor() as cur:
                cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        # The database snapshot pins evidence bytes and immutable asset names.
        name = "database.sql" if connection.vendor == "sqlite" else "database.dump"
        yield from add(name, database())
        for key, path in files():
            if "media/" + key not in manifest:
                with path.open("rb") as source:
                    yield from add("media/" + key, iter(lambda: source.read(CHUNK), b""))
        note = (f"Django {django.get_version()} / {connection.vendor} {connection.Database.__name__}\n"
                "隔离环境先禁用网络、发布、通知和任务。核验 SHA-256，恢复至空库和空媒体目录。"
                "使用 SQLite executescript 或 pg_restore --exit-on-error。配置、法规及发布清单在库内。"
                "单独注入密钥，注销会话、撤销设备和未完成任务。核对内容、管理员登录和导出。")
        yield from add("RESTORE.txt", [note.encode()])
        item.count = len(manifest)
        z.writestr("manifest.json", json.dumps(manifest).encode())
    yield from sink.drain()


def stream(item):
    digest, size, count = hashlib.sha256(), 0, 0
    try:
        for chunk in archive(item):
            if not chunk:
                continue
            size += len(chunk)
            if size > item.estimate or timezone.now() >= item.until:
                raise OSError("超出传输上限")
            if count % 64 == 0 and not Worker.objects.filter(pk=item.worker_id, digest=item.worker.digest,
                                                              revoked=None).exists():
                raise OSError("已撤权")
            count += 1
            digest.update(chunk)
            yield chunk
        Transfer.objects.filter(pk=item.pk, state="传输").update(
            state="待校验", checksum=digest.hexdigest(), size=size, count=item.count)
    finally:
        Transfer.objects.filter(pk=item.pk, state="传输").update(state="中断或过期")
