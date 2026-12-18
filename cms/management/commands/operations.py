import json
import time
from datetime import timedelta, date

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections
from django.utils import timezone

from cms import metrics, notices
from cms.models import Topic


class Command(BaseCommand):
    help = "采集指定来源、生成容量报告或显式处理授权渠道。默认只采样本机资源。"

    def add_arguments(self, parser):
        parser.add_argument("--sources", nargs="+", choices=metrics.SOURCES, default=["host"])
        parser.add_argument("--day", type=date.fromisoformat)
        parser.add_argument("--send", action="store_true")
        parser.add_argument("--watch", action="store_true")
        parser.add_argument("--report", action="store_true")

    def handle(self, sources, day, send, watch, report, **options):
        if report:
            self.stdout.write(json.dumps(metrics.report(), ensure_ascii=False))
            return
        if day and (watch or day > timezone.localdate() or set(sources) & {"host", "tls"}):
            raise CommandError("历史补采仅支持单次访问日志、GA4 和 Search Console")
        next_run = {}
        while True:
            today = timezone.localdate()
            notices.recover()
            for topic in Topic.objects.filter(follow_up__lte=today, follow_up__gt=today-timedelta(days=30)):
                notices.notify(f"topic:{topic.pk}:{topic.follow_up}", "专题复核",
                               f"专题 #{topic.pk} · 已到复核日期", "/")
            for source in sources:
                if time.monotonic() < next_run.get(source, 0):
                    continue
                when = day or (today if source in ("host", "tls") else today-timedelta(days=1))
                offsets = range(3) if not day and source in ("ga4", "search") else [0]
                for offset in offsets:
                    row = metrics.collect(source, when-timedelta(days=offset))
                    self.stdout.write(f"{source} {row.day} {row.status}")
                next_run[source] = time.monotonic() + (300 if source == "host" else 21600)
            if send:
                for pk in notices.pending().values_list("pk", flat=True)[:30]:
                    notices.deliver(pk)
            if not watch:
                return
            close_old_connections()
            time.sleep(30)
