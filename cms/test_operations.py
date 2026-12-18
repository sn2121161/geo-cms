import io
import json
import os
import tempfile
from datetime import timedelta
from unittest.mock import patch

import requests
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from . import metrics, notices
from .models import Article, ChannelRule, Delivery, Grant, MetricDaily, Notice, Release, User
from .publishing import decide, failure
from .test_workers import login


@override_settings(ALLOW_TEAM=True)
class OperationsTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_superuser("ops", email="ops@example.org")
        self.reviewer = User.objects.create_user("reviewer")
        self.reviewer.groups.add(Group.objects.create(name="审核员"))
        Grant.objects.create(user=self.reviewer, category="cases")
        login(self.client, self.owner)
        self.day = timezone.localdate()

    def test_inbox_is_scoped(self):
        call_command("demo_content")
        article = Article.objects.get(status="已退回")
        decide(self.owner, article.pk, article.latest_revision_id, "提交")
        notices.notify("fault", "采集异常", "内部采集异常", "/operations/")
        login(self.client, self.reviewer)
        for path in ("/operations/", "/operations/?demo=1", "/operations/?format=json"):
            self.assertEqual(self.client.get(path).status_code, 403)
        self.assertEqual(self.client.post("/operations/", {"action": "channels"}).status_code, 403)
        page = self.client.get("/inbox/")
        self.assertNotContains(page, "内部采集异常")
        self.assertContains(page, "文章待审")
        self.assertEqual(self.client.post("/inbox/", {"id": Notice.objects.get(key="fault").pk}).status_code, 404)
        item = Notice.objects.filter(recipient=self.reviewer).last()
        self.assertEqual(self.client.post("/inbox/", {"id": item.pk}).url, item.path)
        Grant.objects.all().delete()
        self.assertNotContains(self.client.get("/inbox/"), "文章待审")

    def test_external_dispatch_separate_from_release(self):
        self.client.post("/operations/", {"action": "channels", "email": "发布异常", "feishu": "发布异常"})
        batch = Release.objects.create(actor=self.owner, due=timezone.now(), key="test")
        failure(batch, "internal detail")
        email, bot = Delivery.objects.get(channel="email"), Delivery.objects.get(channel="feishu")
        with patch("cms.notices.send_feishu") as hook, patch("cms.notices.send_email") as mail:
            notices.deliver(bot.pk)
            hook.assert_not_called()
            with self.settings(LOCAL=False), patch.dict(os.environ, CMS_ENABLE_FEISHU="1", CMS_ENABLE_EMAIL="1"):
                hook.side_effect = ValueError("private detail")
                notices.deliver(bot.pk)
                notices.deliver(email.pk)
                self.assertNotIn("internal detail", mail.call_args.args[1])
                self.assertEqual(mail.call_count, 1)
            self.assertNotContains(self.client.get("/operations/"), "private detail")
            payload = {"action": "retry", "id": bot.pk, "attempt": "1"}
            self.assertEqual(self.client.post("/operations/", payload).status_code, 302)
            self.assertEqual(self.client.post("/operations/", payload).status_code, 409)
            with self.settings(LOCAL=False), patch.dict(os.environ, CMS_ENABLE_FEISHU="1"):
                hook.side_effect = None
                notices.deliver(bot.pk)
                notices.deliver(bot.pk)
                self.assertEqual(hook.call_count, 2)
            bot.refresh_from_db()
            self.assertEqual((bot.attempts, bot.state), (2, "已投递"))
        batch.refresh_from_db()
        self.assertEqual((batch.attempt, batch.state), (0, "检查失败"))

    def test_duplicate_revocation_and_expiry(self):
        ChannelRule.objects.create(kind="文章待审", email=True)
        for _ in range(2):
            notices.notify("same", "文章待审", "待审", "/", category="cases")
        self.assertEqual(Delivery.objects.count(), 2)
        self.reviewer.grant_set.all().delete()
        row = Delivery.objects.get(notice__recipient=self.reviewer)
        notices.deliver(row.pk)
        row.refresh_from_db()
        self.assertEqual(row.state, "已取消")
        Notice.objects.update(created=timezone.now()-timedelta(days=31))
        call_command("prune_security")
        self.assertFalse(Delivery.objects.exists())

    def test_uncertain_timeout(self):
        ChannelRule.objects.create(kind="任务暂停", feishu=True)
        notices.notify("timeout", "任务暂停", "已暂停", "/ai/")
        row = Delivery.objects.get()
        with self.settings(LOCAL=False), patch.dict(os.environ, CMS_ENABLE_FEISHU="1"), patch(
                "cms.notices.send_feishu", side_effect=requests.Timeout) as hook:
            notices.deliver(row.pk)
            notices.deliver(row.pk)
            self.assertEqual(hook.call_count, 1)
        row.refresh_from_db()
        self.assertEqual(row.state, "待核对")

    def test_signed_bot_and_smtp_no_network(self):
        routes = json.dumps({str(self.owner.pk): {
            "hook": "https://open.feishu.cn/open-apis/bot/v2/hook/synthetic", "secret": "fixture"}})
        with patch.dict(os.environ, CMS_FEISHU_ROUTES=routes), patch("cms.notices.requests.Session") as session:
            send = session.return_value.__enter__.return_value.post
            send.return_value.status_code = 200
            send.return_value.json.return_value = {"code": 1}
            with self.assertRaises(ValueError):
                notices.send_feishu(self.owner, "测试")
            self.assertIn("sign", send.call_args.kwargs["json"])
            self.assertFalse(send.call_args.kwargs["allow_redirects"])
            send.return_value.json.return_value = {"code": 0}
            notices.send_feishu(self.owner, "测试")
        with patch.dict(os.environ, CMS_SMTP_HOST="example.org", CMS_SMTP_USER="fixture",
                        CMS_SMTP_PASSWORD="fixture", CMS_MAIL_FROM="test@example.org"), patch(
                        "cms.notices.EmailBackend") as backend:
            backend.return_value.send_messages.return_value = 1
            notices.send_email(self.owner, "测试")
            self.assertTrue(backend.call_args.kwargs["use_tls"])
            message = backend.return_value.send_messages.call_args.args[0][0]
            self.assertEqual(message.to, [self.owner.email])

    def test_delay_and_missing_metrics(self):
        self.assertContains(self.client.get("/operations/"), "未接入")
        with patch.dict(os.environ, CMS_GA4_TOKEN="fixture", CMS_GA4_PROPERTY="123"), patch(
                "cms.metrics.google") as google:
            google.return_value = {}
            self.assertEqual(metrics.collect("ga4", self.day).status, "可能延迟")
            self.assertContains(self.client.get("/operations/"), "可能延迟")
            google.side_effect = [{"rows": [{"metricValues": [{"value": "0"}, {"value": "12"}]}]},
                                  {"rows": [{"dimensionValues": [{"value": "/private/path"}]}]}]
            self.assertEqual(metrics.collect("ga4", self.day).values, dict(users=0, views=12, popular=[]))
            google.side_effect = requests.Timeout
            for _ in range(2):
                row = metrics.collect("ga4", self.day)
            self.assertEqual(row.values["views"], 12)
            self.assertContains(self.client.get("/operations/"), "采集失败")
            self.assertEqual(MetricDaily.objects.count(), 1)
            self.assertEqual(Notice.objects.count(), 1)
        with patch.dict(os.environ, CMS_GSC_TOKEN="fixture", CMS_GSC_SITE="sc-domain:example.org"), patch(
                "cms.metrics.google", return_value={"rows": [dict(impressions=10, clicks=1, ctr=.1, position=2.3)]}):
            self.assertEqual(metrics.collect("search", self.day).values["ctr"], 10)

    def test_private_aggregate(self):
        with tempfile.NamedTemporaryFile() as f:
            for status, ua in [(404, "fixturebot"), (502, "browser")]:
                f.write(f'192.0.2.1 - - [12/Jan/2026:12:10:00 +0800] "GET /private HTTP/1.1" {status} 45 "-" "{ua}"\n'.encode())
            f.flush()
            with patch.dict(os.environ, CMS_ACCESS_FILE=f.name):
                row = metrics.collect("access", self.day.replace(year=2026, month=1, day=12))
                self.assertEqual(row.values, {"404": 1, "5xx": 1, "requests": 2, "bots": 1})

    def test_capacity_report(self):
        values = metrics.host(self.day)
        metrics.store("host", self.day, "正常", dict(values, memory=None, waiting=6, disk=2))
        metrics.store("host", self.day, "正常", dict(values, memory=None, waiting=2, disk=3))
        self.assertEqual(Notice.objects.filter(kind="资源预警").count(), 1)
        report = self.client.get("/operations/?format=json").json()
        self.assertEqual((report["observed"], report["samples"], report["disk"], report["waiting"]), (1, 2, 2, 6))
        self.assertIsNone(report["memory"])
        output = io.StringIO()
        call_command("operations", report=True, stdout=output)
        self.assertEqual(json.loads(output.getvalue()), report)

    def test_sample_independent(self):
        call_command("demo_operations", stdout=io.StringIO())
        self.assertEqual(metrics.report()["samples"], 0)
        self.assertEqual(metrics.report(sample=True)["observed"], 29)
        self.assertContains(self.client.get("/operations/?demo=1"), "模拟重试")
        row = Delivery.objects.get(channel="feishu")
        with patch("cms.notices.send_feishu") as hook:
            self.client.post("/operations/?demo=1", dict(action="retry", id=row.pk, attempt=1))
            hook.assert_not_called()
        row.refresh_from_db()
        self.assertEqual(row.state, "模拟成功")

    def test_late_release_alert_and_report(self):
        Release.objects.create(actor=self.owner, due=timezone.now()-timedelta(minutes=10), key="late")
        for _ in range(2):
            call_command("operations", stdout=io.StringIO())
        self.assertEqual(Notice.objects.filter(kind="资源预警", subject__startswith="发布").count(), 1)
        self.assertGreaterEqual(metrics.report()["overdue"], 600)
        self.assertEqual(metrics.report()["sources"]["host"]["days"], 1)
        self.assertEqual(Release.objects.get().state, "已预约")

    def test_tls_and_unconfigured(self):
        with patch.dict(os.environ, clear=True):
            self.assertEqual(metrics.collect("tls", self.day).status, "未接入")
        metrics.store("tls", self.day, "正常", {"days": 10})
        self.assertEqual(Notice.objects.get().kind, "资源预警")

    def test_unapproved_channel_cannot_block_queue(self):
        ChannelRule.objects.create(kind="资源预警", email=True, feishu=True)
        notices.notify("demo-limit", "资源预警", "合成阈值", "/operations/")
        self.assertFalse(notices.pending().exists())
        with self.settings(LOCAL=False), patch.dict(os.environ, CMS_ENABLE_FEISHU="1", CMS_ENABLE_EMAIL="0"):
            self.assertEqual(notices.pending().get().channel, "feishu")
            row = notices.pending().get()
            Delivery.objects.filter(pk=row.pk).update(state="投递中", updated=timezone.now()-timedelta(minutes=6))
            notices.recover()
            row.refresh_from_db()
            self.assertEqual(row.state, "待核对")
