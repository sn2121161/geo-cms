"""Bounded daily aggregates. No raw URLs, visitor identifiers or provider responses are stored."""
import math
import os
import re
import shutil
import socket
import ssl
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import requests
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import Article, Delivery, Job, MetricDaily, Release
from .notices import notify

SOURCES = {"ga4": "GA4", "search": "Search Console", "access": "访问日志", "tls": "证书", "host": "资源与队列"}
GIB = 1024**3
FIELDS = {
    "ga4": {"users": "活跃用户", "views": "浏览量"},
    "search": {"impressions": "展示", "clicks": "点击", "ctr": "点击率 (%)", "position": "平均排名"},
    "access": {"requests": "请求", "404": "404", "5xx": "5xx", "bots": "爬虫估算"},
    "host": {"disk": "磁盘可用 (GiB)", "memory": "可用内存 (MiB)", "load": "一分钟负载",
             "evidence": "原件 (GB)", "due": "到期发布", "waiting": "AI 排队",
             "overdue": "发布逾期 (秒)", "running": "AI 运行", "messages": "通知积压", "failed": "异常投递"},
    "tls": {"days": "有效天数"},
}


def google(url, token, body):
    with requests.Session() as session:
        session.trust_env = False
        result = session.post(url, json=body, headers={"Authorization": "Bearer " + token},
                              timeout=15, allow_redirects=False)
        if result.status_code != 200:
            raise ValueError("授权或请求失败")
        return result.json()


def ga4(day):
    prop = os.environ["CMS_GA4_PROPERTY"]
    if not re.fullmatch("[0-9]+", prop):
        raise ValueError("属性无效")
    url = f"https://analyticsdata.googleapis.com/v1beta/properties/{prop}:runReport"
    token = os.environ["CMS_GA4_TOKEN"]
    dates = [{"startDate": day.isoformat(), "endDate": day.isoformat()}]
    totals = google(url, token, dict(dateRanges=dates, metrics=[{"name": "activeUsers"},
                                                               {"name": "screenPageViews"}]))
    if not totals.get("rows"):
        return {}
    users, views = [int(v["value"]) for v in totals["rows"][0]["metricValues"]]
    top = google(url, token, dict(dateRanges=dates, metrics=[{"name": "screenPageViews"}],
                  dimensions=[{"name": "pagePath"}], limit=100,
                  orderBys=[{"metric": {"metricName": "screenPageViews"}, "desc": True}]))
    # Restrict stored paths to known articles. Never retain arbitrary request URLs.
    paths = {a.url: a.pk for a in Article.objects.only("pk", "category", "slug").iterator()}
    popular = []
    for row in top.get("rows", []):
        pk = paths.get(row["dimensionValues"][0]["value"])
        if pk:
            popular.append([pk, int(row["metricValues"][0]["value"])])
        if len(popular) == 5:
            break
    return dict(users=users, views=views, popular=popular)


def search(day):
    site = quote(os.environ["CMS_GSC_SITE"], safe="")
    url = f"https://www.googleapis.com/webmasters/v3/sites/{site}/searchAnalytics/query"
    result = google(url, os.environ["CMS_GSC_TOKEN"], dict(startDate=day.isoformat(),
                    endDate=day.isoformat(), dataState="final", type="web"))
    if not result.get("rows"):
        return {}
    row = result["rows"][0]
    return dict(impressions=int(row["impressions"]), clicks=int(row["clicks"]),
                ctr=round(float(row["ctr"])*100, 2), position=round(float(row["position"]), 2))


COMBINED = re.compile(r'^\S+ \S+ \S+ \[([^]]+)\] "[^"]*" (\d{3}) \S+ "[^"]*" "([^"]*)"')
BOT = re.compile(r"bot|crawler|spider|slurp|bingpreview", re.I)


def access(day):
    data = {"requests": 0, "404": 0, "5xx": 0, "bots": 0}
    with open(os.environ["CMS_ACCESS_FILE"], "rb") as stream:
        while raw := stream.readline(32769):
            if len(raw) > 32768:
                raise ValueError("日志行太长")
            match = COMBINED.match(raw.decode("utf-8", "replace"))
            if not match:
                raise ValueError("不支持的日志格式")
            stamp, code, ua = match.groups()
            if datetime.strptime(stamp, "%d/%b/%Y:%H:%M:%S %z").astimezone(
                    timezone.get_default_timezone()).date() != day:
                continue
            data["requests"] += 1
            data["404"] += code == "404"
            data["5xx"] += code.startswith("5")
            data["bots"] += bool(BOT.search(ua))
    return data if data["requests"] else {}


def tls(day):
    host = os.environ["CMS_TLS_HOST"]
    if not re.fullmatch(r"[A-Za-z0-9.-]+", host):
        raise ValueError("主机名无效")
    with socket.create_connection((host, 443), timeout=8) as sock:
        with ssl.create_default_context().wrap_socket(sock, server_hostname=host) as conn:
            expiry = ssl.cert_time_to_seconds(conn.getpeercert()["notAfter"])
    return {"days": math.floor((expiry - timezone.now().timestamp())/86400)}


def host(day):
    from .evidence import usage
    memory = None
    info = Path("/proc/meminfo")
    if info.exists():
        for line in info.read_text().splitlines():
            if line.startswith("MemAvailable:"):
                memory = int(line.split()[1]) // 1024
    media = Path(settings.MEDIA_ROOT)
    disk = shutil.disk_usage(media if media.exists() else settings.BASE_DIR).free
    now = timezone.now()
    due = Q(state="已预约", due__lte=now) | Q(state__in=["部署失败", "检查失败"], retry_at__lte=now)
    oldest = Release.objects.filter(state="已预约", due__lte=now).order_by("due").first()
    retry = Release.objects.filter(state__in=["部署失败", "检查失败"], retry_at__lte=now).order_by("retry_at").first()
    overdue = 0
    if oldest or retry:
        planned = min(t for t in (oldest and oldest.due, retry and retry.retry_at) if t)
        overdue = int((now-planned).total_seconds())
    return dict(overdue=overdue, disk=math.floor(disk*100/GIB)/100, memory=memory, load=round(os.getloadavg()[0], 2),
                evidence=round(usage()/10**9, 5), due=Release.objects.filter(due).count(),
                waiting=Job.objects.filter(state="排队").count(), running=Job.objects.filter(state="运行").count(),
                messages=Delivery.objects.filter(state__in=["待投递", "投递中"]).count(),
                failed=Delivery.objects.filter(state__in=["失败", "待核对"]).count())


READERS = {"host": host, "access": access, "ga4": ga4, "search": search, "tls": tls}
REQUIRED = {"host": (), "ga4": ("CMS_GA4_TOKEN", "CMS_GA4_PROPERTY"),
            "search": ("CMS_GSC_TOKEN", "CMS_GSC_SITE"), "access": ("CMS_ACCESS_FILE",), "tls": ("CMS_TLS_HOST",)}


def warnings(source, data):
    if source == "tls" and data.get("days", 99) <= 14:
        yield "证书有效期不足 15 天"
    if source == "host":
        if data["disk"] < 5:
            yield "磁盘可用不足 5 GiB"
        if data["memory"] is not None and data["memory"] < 1024:
            yield "内存可用不足 1 GiB"
        if data.get("overdue", 0) >= 300:
            yield "发布已逾期 5 分钟，请检查调度"
        if data["evidence"] >= 9:
            yield "法规原件达到容量上限的 90%"


@transaction.atomic
def store(source, day, status, values, sample=False):
    now = timezone.now()
    row, _ = MetricDaily.objects.select_for_update().get_or_create(
        source=source, day=day, sample=sample, defaults={"status": status})
    row.collected, row.status = now, status
    if status == "正常":
        if source == "host":
            previous = row.values
            for key in ("disk", "memory", "load", "waiting", "running", "due", "overdue", "messages"):
                series = [x for x in (previous.get("peak_"+key), values[key]) if x is not None]
                if series:
                    values["peak_"+key] = (min if key in ("disk", "memory") else max)(series)
            values["samples"] = previous.get("samples", 0) + 1
        row.succeeded, row.values = now, values
    row.save()
    if not sample:
        if status == "采集失败":
            notify(f"collect:{source}:{day}", "采集异常", f"{SOURCES[source]} · {day} 采集失败", "/operations/")
        elif status == "正常":
            for message in warnings(source, values):
                notify(f"threshold:{day}:{message}", "资源预警", message, "/operations/")
    return row


def collect(source, day):
    if not all(os.getenv(key) for key in REQUIRED[source]):
        return store(source, day, "未接入", {})
    try:
        values = READERS[source](day)
        if any(isinstance(v, (int, float)) and (not math.isfinite(v) or v < 0) for v in values.values()):
            raise ValueError("无效指标")
        state = "正常" if values else "暂无数据"
        if not values and source in ("ga4", "search") and day >= timezone.localdate()-timedelta(days=3):
            state = "可能延迟"
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError, requests.RequestException):
        state, values = "采集失败", {}
    return store(source, day, state, values)


def report(days=30, sample=False):
    today = timezone.localdate()
    start = today - timedelta(days=days-1)
    rows = list(MetricDaily.objects.filter(day__range=(start, today), sample=sample).order_by("-collected"))
    history = [r for r in rows if r.source == "host" and r.succeeded]
    result = {"start": str(start), "end": str(today), "days": days, "observed": len(history),
              "sample": sample, "samples": sum(r.values["samples"] for r in history)}
    for key in ("disk", "memory", "load", "waiting", "running", "due", "overdue", "messages"):
        readings = [r.values["peak_"+key] for r in history if "peak_"+key in r.values]
        result[key] = (min if key in ("disk", "memory") else max)(readings) if readings else None
    result["sources"] = {}
    for name in SOURCES:
        group = [r for r in rows if r.source == name]
        result["sources"][name] = {
            "days": sum(1 for row in group if row.succeeded),
            "failed_days": sum(1 for row in group if row.status == "采集失败"),
            "last": group[0].collected.isoformat() if group else None,
        }
    return result
