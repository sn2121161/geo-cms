"""Mac keychain and private, non-overwriting backup storage."""
import ctypes as c
import hashlib
import json
import os
import shutil
import sys
import uuid
import zipfile
from pathlib import Path

ROOT = Path.home() / "Library/Application Support/geo-worker"
BACKUPS = ROOT / "backups"


def private(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if (path.resolve() != path or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077
            or any((p / ".git").exists() for p in [path, *path.parents])):
        raise ValueError("需要独立的本人专属目录")


def keychain(account, value=None):
    if sys.platform != "darwin":
        raise ValueError("仅支持 Mac 钥匙串")
    sec = c.CDLL("/System/Library/Frameworks/Security.framework/Security")
    cf = c.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    name, account = b"geo-worker", account.encode()
    args = (None, len(name), name, len(account), account)
    length, ptr, item = c.c_uint32(), c.c_void_p(), c.c_void_p()
    status = sec.SecKeychainFindGenericPassword(*args, c.byref(length), c.byref(ptr), c.byref(item))
    try:
        if value is None:
            if status:
                raise ValueError("请先配对")
            return c.string_at(ptr, length.value).decode()
        raw = value.encode()
        if status == -25300:
            status = sec.SecKeychainAddGenericPassword(*args, len(raw), raw, None)
        elif not status:
            status = sec.SecKeychainItemModifyAttributesAndData(item, None, len(raw), raw)
        if status:
            raise ValueError("无法更新钥匙串")
    finally:
        if ptr:
            sec.SecKeychainItemFreeContent(None, ptr)
        if item:
            cf.CFRelease(item)


def verify(path):
    with zipfile.ZipFile(path) as z:
        entries = z.namelist()
        manifest = json.loads(z.read("manifest.json"))
        if (len(entries) != len(manifest) + 1 or set(entries) != set(manifest) | {"manifest.json"}
                or "RESTORE.txt" not in manifest or not {"database.sql", "database.dump"} & manifest.keys()):
            raise ValueError("清单不完整")
        for name, expected in manifest.items():
            if Path(name).is_absolute() or ".." in Path(name).parts or "\\" in name:
                raise ValueError("无效路径")
            with z.open(name) as member:
                if [z.getinfo(name).file_size, hashlib.file_digest(member, "sha256").hexdigest()] != expected:
                    raise ValueError("文件摘要不符")
    with path.open("rb") as f:
        return dict(checksum=hashlib.file_digest(f, "sha256").hexdigest(), count=len(manifest),
                    size=path.stat().st_size)


def receive(api, number, estimate, folder=BACKUPS):
    private(folder)
    base = f"backups/{number}/"
    temp = folder / f"geo-{number}-{uuid.uuid4().hex}.partial"
    dest = temp.with_suffix(".zip")
    try:
        if shutil.disk_usage(folder).free < estimate:
            raise ValueError("空间不足")
        with temp.open("xb") as out, api(base + "stream", stream=True) as source:
            os.fchmod(out.fileno(), 0o600)
            while chunk := source.read(65536):
                if out.tell() + len(chunk) > estimate:
                    raise ValueError("超出估算")
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        receipt = verify(temp)
        os.link(temp, dest)
        temp.unlink()
        api(base + "finish", receipt)
        return dest
    except Exception:
        api(base + "finish", {"failed": True})
        raise
