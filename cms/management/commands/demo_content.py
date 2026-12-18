from django.conf import settings
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from cms.contract import CATEGORIES
from cms.models import Article, Topic
from cms.publishing import decide


def sample(number):
    category = ("cases", "guides", "checklists", "guides", "cases")[number]
    label = ("包装标识核对", "资料版本管理", "出库前的三项检查", "说明书如何归档", "样品编号复核")[number]
    return category, {
        "meta": {"title": "演示稿 · " + label, "description": "合成样例，仅用于验证编辑和审核操作。",
                 "tldr": "逐项确认编号、版本和记录位置，留下核查依据。",
                 "category": CATEGORIES[category], "pubDate": str(timezone.localdate()),
                 "productType": "园林设备", "markets": ["示例市场"], "tags": ["合成演示"],
                 "sources": [{"name": "示例资料", "url": "https://example.org/sample"}],
                 "faqs": [{"q": "可以对外发布吗？", "a": "此为合成演练。"},
                          {"q": "如何复核？", "a": "对照样例记录。"}]},
        "body": ("## " + label + "\n\n> 仅供演示，请勿对外引用。\n\n"
                 "| 检查项 | 结果 |\n| --- | --- |\n| 样例编号 | 一致 |\n\n"
                 "1. 核对样例编号。\n2. 记录资料版本。\n3. 确认归档位置。\n"),
        "topics": ["园林设备 · 演练"],
        "facts": [["合成样例", "样例第一段", "合成记录", "演练人员", str(timezone.localdate())]],
    }


class Command(BaseCommand):
    help = "仅向本地演示库添加五篇合成稿，不覆盖已有记录"

    @transaction.atomic
    def handle(self, **options):
        if not settings.LOCAL or Article.objects.exclude(baseline="").exists():
            raise CommandError("仅允许使用本地演示库")
        owner = User.objects.filter(is_superuser=True, is_active=True).first()
        if not owner:
            raise CommandError("请先建立演示管理员")
        topic, _ = Topic.objects.get_or_create(name="园林设备 · 演练")
        for i in range(5):
            category, data = sample(i)
            a, new = Article.objects.get_or_create(slug=f"demo-{i+1}", defaults={"category": category, "data": data})
            if new:
                a.topics.add(topic)
                a.save_revision(user=owner)
                decide(owner, a.pk, a.latest_revision_id, "提交")
                if i < 3:
                    decide(owner, a.pk, a.latest_revision_id, "通过", "演练预置审批，仅限合成稿")
                if i == 4:
                    decide(owner, a.pk, a.latest_revision_id, "退回", "请补充样例编号的核查位置。")
