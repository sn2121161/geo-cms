"""Bounded evidence storage and opt-in, host-pinned source checks."""
import hashlib
import ipaddress
import os
import shutil
import socket
import time
import unicodedata
from datetime import timedelta
from urllib.parse import urljoin, urlsplit

import urllib3
from bs4 import BeautifulSoup
from django.conf import settings
from django.db import transaction
from django.db.models import F, Max, Sum
from django.utils import timezone

from .notices import notify
from .models import Evidence, EvidenceQuota, Law, LawCheck, LawLink, LawVersion

CAP = 10_000_000_000
MAX_FILE = 16_000_000
RESERVE = 3 * 1024**3
INTERVAL = {"每日": 1, "每周": 7, "每月": 30}


def fold(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def usage():
    return Evidence.objects.filter(online=True).aggregate(total=Sum("size"))["total"] or 0


def guard_size(size):
    if not 0 < size <= min(CAP, MAX_FILE):
        raise ValueError("原件为空或超过单件上限")
    guard_disk(settings.BASE_DIR, size)


def guard_disk(path, size=0):
    if shutil.disk_usage(path).free < RESERVE + size:
        raise ValueError("磁盘剩余空间不足")


def bounded(chunks):
    result = bytearray()
    for part in chunks:
        if len(result) + len(part) > min(CAP, MAX_FILE):
            raise ValueError("原件超过单件上限")
        result.extend(part)
    guard_size(len(result))
    return bytes(result)


def validate_source(url):
    p = urlsplit(url)
    if (p.scheme != "https" or not p.hostname or p.username is not None or p.port not in (443, None)
            or len(url) > 500 or "\\" in url or any(c.isspace() for c in url)):
        raise ValueError("来源须为可信 HTTPS 地址")
    return p


def fetch(url):
    hosts = os.environ.get("CMS_LAW_HOSTS", "").lower().split(",")
    deadline = time.monotonic() + 25
    for _ in range(4):
        p = validate_source(url)
        if p.hostname not in hosts or time.monotonic() > deadline:
            raise ValueError("来源未列入允许名单或已超时")
        ips = [ipaddress.ip_address(i[4][0]) for i in socket.getaddrinfo(p.hostname, 443, type=socket.SOCK_STREAM)]
        if not ips or any(not ip.is_global or ip.is_multicast for ip in ips):
            raise ValueError("拒绝非公开地址")
        pool = urllib3.HTTPSConnectionPool(str(ips[0]), port=443, server_hostname=p.hostname,
                                          assert_hostname=p.hostname, cert_reqs="CERT_REQUIRED")
        try:
            r = pool.urlopen("GET", (p.path or "/") + ("?" + p.query if p.query else ""),
                             headers={"Host": p.hostname, "Accept-Encoding": "identity"},
                             timeout=urllib3.Timeout(connect=4, read=5), retries=False,
                             redirect=False, preload_content=False)
            try:
                if r.status in (301, 302, 303, 307, 308):
                    url = urljoin(url, r.headers["Location"])
                    continue
                if r.status != 200 or r.headers.get("Content-Encoding", "identity") != "identity":
                    raise ValueError("来源未返回可核对内容")
                guard_size(int(r.headers.get("Content-Length", MAX_FILE)))
                def stream():
                    for chunk in r.stream(65536, decode_content=False):
                        if time.monotonic() > deadline:
                            raise ValueError("读取超时")
                        yield chunk
                return bounded(stream()), url, r.headers.get("Last-Modified", "")[:120]
            finally:
                r.close()
        finally:
            pool.close()
    raise ValueError("来源跳转过多")


def extract(raw, transcript=""):
    if raw.startswith(b"%PDF-"):
        if b"%%EOF" not in raw[-2048:] or not transcript.strip():
            raise ValueError("PDF 需要提供可核对的文本")
        return transcript.strip()
    if b"\x00" in raw:
        raise ValueError("仅支持 UTF-8 文本、网页或附有文本的 PDF")
    text = raw.decode("utf-8-sig").strip()
    if text.startswith("<"):
        soup = BeautifulSoup(text, "html.parser")
        for node in soup.select("script,style,nav,footer,header,noscript"):
            node.decompose()
        text = (soup.find("main") or soup.body or soup).get_text("\n", strip=True)
    if not text or len(text) > 500000:
        raise ValueError("可检索正文为空或超过 50 万字符")
    return text


def lock_quota():
    # Take a write lock before any read, including on a newly created SQLite database.
    EvidenceQuota.objects.bulk_create([EvidenceQuota(pk=1)], ignore_conflicts=True)
    EvidenceQuota.objects.filter(pk=1).update(serial=F("serial")+1)


def offline(blob):
    # A shared object leaves storage as a single unit. Every reference sees
    # the offline marker and missing bytes in the same database commit.
    Evidence.objects.filter(pk=blob.pk).update(payload=None, online=False)


def store(raw, digest):
    guard_size(len(raw))
    existing = Evidence.objects.filter(pk=digest, online=True).defer("payload").first()
    if existing:
        return existing
    required = usage() + len(raw) - CAP
    if required > 0:
        current = set(LawVersion.objects.values("law_id").annotate(last=Max("pk")).values_list("last", flat=True))
        active = set(LawVersion.objects.filter(pk__in=current).values_list("evidence_id", flat=True))
        active.update(LawVersion.objects.filter(decision="已批准").values_list("evidence_id", flat=True))
        candidates = Evidence.objects.filter(online=True).defer("payload").order_by("accessed", "digest")
        for blob in sorted(candidates, key=lambda obj: obj.pk in active):
            offline(blob)
            required -= blob.size
            if required <= 0:
                break
        if required > 0:
            raise ValueError("原件容量不足")
    blob, _ = Evidence.objects.update_or_create(pk=digest, defaults={
        "payload": raw, "size": len(raw), "online": True, "accessed": timezone.now()})
    return blob


@transaction.atomic
def ingest(law, raw, url, source_time="", transcript="", impact="中", task_key=None):
    validate_source(url)
    guard_size(len(raw))
    text = extract(raw, transcript)
    digest = hashlib.sha256(raw).hexdigest()
    lock_quota()
    law = Law.objects.select_for_update().get(pk=law.pk, deleted_at=None)
    old = law.versions.order_by("-pk").first()
    result = "首次收录"
    historical = law.versions.filter(evidence_id=digest, evidence__online=False).exists()
    if historical:
        store(raw, digest)
        result = "原件已恢复"
    elif old and old.evidence_id == digest:
        result = "无变化"
        store(raw, digest)
    elif old and fold(old.text) == fold(text) and not raw.startswith(b"%PDF-"):
        result = "仅格式变化"
    else:
        if old:
            result = "正文变更"
        new = LawVersion.objects.create(law=law, evidence=store(raw, digest), text=text,
                                        url=url, source_time=source_time, impact=impact)
        index_text(new)
        if old:
            notify(f"law:{new.pk}", "高影响法规" if impact == "高" else "法规变更",
                   f"法规 #{law.pk} · 正文变化，需复核", f"/laws/{law.pk}/", owner=None if impact == "高" else old.reviewer)
            previous = law.versions.filter(decision="已批准").first() or old
            LawLink.objects.bulk_create([LawLink(version=new, article_id=x.article_id, clause=x.clause)
                                         for x in previous.links.all()])
    return LawCheck.objects.create(law=law, result=result, digest=digest, url=url,
                                   source_time=source_time, task_key=task_key)


def check(law, task_key=None):
    try:
        raw, url, stamp = fetch(law.source)
        return ingest(law, raw, url, stamp, task_key=task_key)
    except (OSError, ValueError, KeyError, urllib3.exceptions.HTTPError):
        with transaction.atomic():
            row = LawCheck.objects.create(law=law, result="下载或解析失败，需人工检查", task_key=task_key)
            notify(f"check:{row.pk}", "采集异常", f"法规 #{law.pk} · 下载或解析失败", f"/laws/{law.pk}/")
            return row


def poll_sources():
    now = timezone.now()
    for law in Law.objects.filter(next_check__lte=now, deleted_at=None, frequency__in=INTERVAL)[:20]:
        if Law.objects.filter(pk=law.pk, next_check=law.next_check).update(
                next_check=now+timedelta(days=INTERVAL[law.frequency])):
            check(law)


def index_text(version):
    import re
    from .models import LawParagraph
    rows = []
    for position, text in enumerate(version.text.splitlines()):
        normalized = fold(text)
        if not normalized:
            continue
        # Chinese overlapping bigrams supplement literal substring matching.
        words = re.findall(r"(?=([\u3400-\u9fff]{2}))", normalized)
        terms = set(re.findall(r"[a-z]+|[0-9]+", normalized))
        terms.update(x for x in words if x)
        rows.append(LawParagraph(version=version, position=position, normalized=normalized,
                                 terms=" " + " ".join(sorted(terms)) + " "))
        if len(rows) == 200:
            LawParagraph.objects.bulk_create(rows)
            rows = []
    LawParagraph.objects.bulk_create(rows)
