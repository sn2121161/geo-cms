from copy import deepcopy

from django.conf import settings
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from cms.evidence import ingest, offline
from cms.laws import review
from cms.models import Article, Law, LawLink, SiteState, SiteVersion
from cms.site_config import defaults


class Command(BaseCommand):
    help = "生成本地合成法规及一次待人工确认的变更"

    @transaction.atomic
    def handle(self, **options):
        if not settings.LOCAL or Article.objects.exclude(baseline="").exists():
            raise CommandError("仅限隔离演练库")
        owner = User.objects.filter(is_superuser=True, is_active=True).first()
        if not owner:
            raise CommandError("请先创建演示管理员")
        samples = [
            ("园林设备标识规范", "示例区甲", "园林机械", "产品安全", "设备铭牌应列明批次编号。", "garden"),
            ("电池回收标识办法", "示例区乙", "电池", "环境保护", "回收说明应独立标注。", "files"),
            ("报关资料留存规则", "示例区甲", "电子设备", "通关", "报关记录应与出库编号关联。", "files"),
        ]
        for i, (title, market, product, kind, text, topic) in enumerate(samples, 1):
            slug = f"demo-rule-{i}"
            law, created = Law.objects.get_or_create(slug=slug, defaults={
                "number":f"DEMO-{i:02}/2026", "title":title+"（演示）", "market":market, "product":product,
                "kind":kind, "issuer":"合成资料中心", "source":f"https://example.org/{slug}"})
            if not created:
                continue
            for n in range(2 if i == 1 else 1):
                raw = f"第七条　{text}\n示例修订 {n+1}。"
                if i != 2:
                    raw += "\n受限证据词：松针蓝图。"
                else:
                    raw += "\nRecycling label instructions."
                ingest(law, raw.encode(), law.source)
                v = law.versions.last()
                a = Article.objects.filter(slug=f"demo-{i}").first()
                if a:
                    LawLink.objects.get_or_create(version=v, article=a, clause="第七条")
                review(owner, law, v, {"action":"批准", "summary":text, "state":"已生效",
                    "form":"整合文本" if n else "正式文本", "relation":"修订首版第七条" if n else "",
                    "topics":topic, "confirm":"yes", "rights":"yes" if i==2 else "",
                    "events":"公布 | 2026-01-10 | 全文 | 第一条\n生效 | 2026-07-01 | 全文 | 第十条\n"
                             "开始适用 | 2027-01-01 | 第七条 | 第十条第一款\n"
                             "分阶段适用 | 2027-06-01 | 第八条 | 第十条第二款"})
            if i == 1:
                offline(law.versions.first().evidence)
                ingest(law, "第七条　铭牌增加样例核对码。\n未审变更：青杉测试。".encode(), law.source, impact="高")
        state, _ = SiteState.objects.get_or_create(pk=1)
        if state.current_id != state.preview_id:
            self.stdout.write("保留现有草稿，请在站点管理手动开启法规入口")
            return
        config = deepcopy(state.preview.config) if state.preview else defaults(True)
        for item in config["nav"] + config["home"]:
            if item.get("href") == "/laws/" or item.get("kind") == "laws":
                item["visible"] = True
        if not state.current or state.current.config != config:
            state.current = state.preview = SiteVersion.objects.create(author=owner, config=config, applied=True)
            state.save()
