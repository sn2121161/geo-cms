from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from cms.metrics import store
from cms.models import Article, Delivery, Notice, User


class Command(BaseCommand):
    help = "生成隔离展示的合成指标和失败投递，不调用外部服务"

    @transaction.atomic
    def handle(self, **options):
        owner = User.objects.filter(is_superuser=True, is_active=True).first()
        if not settings.LOCAL or not owner:
            raise CommandError("请使用已建立管理员的隔离环境")
        article = Article.objects.filter(slug="demo-1", baseline="").first()
        today = timezone.localdate()
        for n in range(30):
            day = today-timedelta(days=n)
            if n == 0:
                store("ga4", day, "可能延迟", {}, True)
            elif n != 11:
                views = 570 - 10*n + (n*37 % 109)
                store("ga4", day, "正常", dict(views=views, users=views//3,
                      popular=[[article.pk, views//5]] if article else []), True)
            if n != 8:
                store("host", day, "正常", dict(disk=18+n/10, memory=1670+n*13, load=0.54,
                      evidence=2.34, overdue=0, due=0, waiting=n % 4, running=1, messages=n % 3, failed=1), True)
        store("search", today-timedelta(days=2), "正常",
              dict(impressions=4200, clicks=168, ctr=4, position=9.6), True)
        store("access", today-timedelta(days=1), "正常",
              {"requests": 1540, "404": 12, "5xx": 0, "bots": 143}, True)
        store("tls", today, "采集失败", {}, True)
        notice, _ = Notice.objects.get_or_create(key=f"demo:{today}", recipient=owner, defaults={
            "sample": True, "kind": "采集异常", "subject": "合成证书探测失败", "path": "/operations/?demo=1"})
        for channel, status in (("email", "模拟成功"), ("feishu", "失败")):
            Delivery.objects.update_or_create(notice=notice, channel=channel,
                defaults=dict(state=status, attempts=1, error="模拟服务不可用" if status == "失败" else ""))
        self.stdout.write("/operations/?demo=1")
