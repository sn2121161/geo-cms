"""Cross-phase rehearsal with synthetic articles and no external calls."""
import io
import json
from datetime import timedelta

from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from . import jobs, metrics, publishing
from .contract import parse
from .laws import public_laws
from .models import Article, ChannelRule, Delivery, Grant, Notice, SiteState, User, Workflow
from .site_config import snapshot
from .test_workers import login


@override_settings(ALLOW_TEAM=True)
class AcceptanceTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_superuser("owner")
        self.review = User.objects.create_user("review")
        self.review.groups.add(Group.objects.create(name="审核员"))
        Grant.objects.create(user=self.review, category="cases")
        login(self.client, self.owner)
        call_command("demo_content")

    def test_review_release_and_discovery(self):
        call_command("demo_laws")
        call_command("demo_jobs", stdout=io.StringIO())
        flow = Workflow.objects.get()
        self.assertEqual(flow.jobs.filter(state="成功").count(), 6)
        jobs.advance(self.owner, flow.pk, "送审", flow.jobs.last().pk)
        article = Article.objects.get(pk=flow.article_id)
        self.assertEqual(article.status, "待审")
        self.assertTrue(Notice.objects.filter(recipient=self.review, kind="文章待审",
                                              path=f"/article/{article.pk}/").exists())
        version = article.latest_revision_id
        publishing.decide(self.review, article.pk, version, "通过", "内部复核说明")
        batch = publishing.plan(self.review, {article.pk: version})
        batch = publishing.advance(batch.pk)
        batch = publishing.advance(batch.pk, "确认合并", self.review, batch.head)
        ChannelRule.objects.create(kind="发布异常", feishu=True)
        publishing.advance(batch.pk, "模拟中断", self.review)
        self.assertEqual(Delivery.objects.filter(notice__kind="发布异常").count(), 1)
        self.assertIsNone(Article.objects.get(pk=article.pk).simulated_live_id)
        self.assertEqual(metrics.host(timezone.localdate())["messages"], 1)
        retry = publishing.advance(batch.pk, "重试", self.review)
        self.assertEqual(retry.merged, batch.merged)
        for _ in range(2):
            publishing.receipt(batch.pk, batch.merged, "synthetic")
        article.refresh_from_db()
        self.assertEqual(article.simulated_live_id, version)
        text = batch.items.get().manifest["markdown"]
        data = parse(text)
        self.assertIn("合成演练修订", data["body"])
        self.assertFalse(data["meta"]["draft"])
        self.assertTrue(set(data["meta"]["markets"]) & {"欧盟", "东南亚", "中东", "拉美"})
        public = text + json.dumps([public_laws(), snapshot(SiteState.objects.get().preview.config)],
                                   ensure_ascii=False)
        for private in ("内部复核说明", "演练人员", "松针蓝图", "青杉测试"):
            self.assertNotIn(private, public)

    def test_selection_tracks_reservations(self):
        article = Article.objects.get(slug="demo-1")
        marker = f'value="{article.pk}:{article.latest_revision_id}"'
        self.assertContains(self.client.get("/"), marker)
        batch = publishing.plan(self.owner, {article.pk: article.latest_revision_id},
                                timezone.now()+timedelta(days=1))
        self.assertNotContains(self.client.get("/"), marker)
        publishing.advance(batch.pk, "取消", self.owner)
        self.assertContains(self.client.get("/"), marker)
