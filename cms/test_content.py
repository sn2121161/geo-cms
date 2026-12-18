import io
import tempfile
from datetime import timedelta

from django.contrib.auth.models import Group, User
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from PIL import Image

from .contract import parse, render
from .models import Article, Asset, Device, Grant, Release
from .publishing import advance, decide, plan, receipt, tick


@override_settings(ALLOW_TEAM=True)
class ContentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_superuser("demo")
        call_command("demo_content")
        cls.reviewer = User.objects.create_user("reviewer")
        cls.reviewer.groups.add(Group.objects.create(name="审核员"))
        Grant.objects.create(user=cls.reviewer, category="cases")

    def setUp(self):
        self.a, self.b, self.c, self.d, self.e = Article.objects.order_by("pk")
        self.login(self.owner)

    def login(self, user):
        Device.objects.get_or_create(user=user, defaults={"last_step": 1})
        self.client.force_login(user)
        session = self.client.session
        session["verified"] = 0
        session.save()

    def make(self, *articles, due=None):
        return plan(self.owner, {a.pk: a.latest_revision_id for a in articles}, due)

    def test_edit_submit_return(self):
        self.assertContains(self.client.get("/"), "内容工作台")
        self.assertContains(self.client.get(f"/article/{self.e.pk}/"), "核查位置")
        payload = {"title": "样例", "category": "cases", "slug": "new-1", "version": 0,
                   "intent": "save", "pubDate": "2026-01-01", "body": self.a.data["body"],
                   "topics": "专题甲，专题乙", "productType": "产品", "markets": "市场",
                   "description": "摘要", "tldr": "结论", "sources": "示例 | https://example.org"}
        self.assertEqual(self.client.post("/new/", payload).status_code, 302)
        a = Article.objects.get(slug="new-1")
        self.assertEqual(a.topics.count(), 2)
        version = a.latest_revision_id
        decide(self.owner, a.pk, version, "提交")
        with self.assertRaises(ValueError):
            decide(self.reviewer, a.pk, version, "退回")
        decide(self.reviewer, a.pk, version, "退回", "待核实")
        payload.update(version=version, body="新正文")
        url = f"/article/{a.pk}/"
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        self.assertContains(self.client.post(url, payload), "已出现新版", status_code=409)
        self.assertContains(self.client.get(url + f"?revision={version}"), "新正文")
        with self.assertRaises(ValueError):
            decide(self.owner, a.pk, version, "通过")

    def test_single(self):
        b = self.make(self.a)
        self.assertEqual(self.make(self.a), b)
        tick()
        b.refresh_from_db()
        self.assertEqual(b.state, "待合并")
        self.assertContains(self.client.get("/"), "确认模拟合并")
        item = b.items.get()
        text = item.manifest["markdown"]
        self.assertNotIn("演练人员", text)
        self.assertNotIn("演练预置审批", text)
        self.assertEqual(render(parse(text)), text)
        self.assertFalse(parse(text)["meta"]["draft"])
        with self.assertRaises(ValueError):
            advance(b.pk, "确认合并", self.owner, "wrong")
        b = advance(b.pk, "确认合并", self.owner, b.head)
        self.assertEqual(b.state, "待回执")
        self.a.refresh_from_db()
        self.assertIsNone(self.a.simulated_live_id)
        with self.assertRaises(ValueError):
            receipt(b.pk, "stale", "1")
        receipt(b.pk, b.merged, "1")
        receipt(b.pk, b.merged, "1")
        self.a.refresh_from_db()
        self.assertEqual(self.a.simulated_live_id, self.a.latest_revision_id)

    def test_schedule_retry(self):
        tomorrow = timezone.now() + timedelta(days=1)
        b = self.make(self.a, self.b, due=tomorrow)
        tick()
        b.refresh_from_db()
        self.assertFalse(b.head)
        self.assertEqual(b.items.count(), 2)
        with self.assertRaises(PermissionDenied):
            advance(b.pk, "取消", self.reviewer)
        advance(b.pk, "改期", self.owner, due=tomorrow + timedelta(days=1))
        Release.objects.filter(pk=b.pk).update(due=timezone.now())
        tick()
        tick()
        b.refresh_from_db()
        self.assertEqual(b.state, "待回执")
        for n in range(4):
            b = advance(b.pk, "模拟中断", self.owner)
            self.assertEqual(b.retry_at is None, n == 3)
            b = advance(b.pk, "重试", self.owner)
        receipt(b.pk, b.merged, "example")
        self.assertEqual(Article.objects.exclude(simulated_live=None).count(), 2)

    def test_cancel_and_expiry(self):
        b = self.make(self.a, due=timezone.now()+timedelta(days=1))
        advance(b.pk, "取消", self.owner)
        self.assertEqual(advance(b.pk).state, "已取消")
        b = self.make(self.b, due=timezone.now()+timedelta(days=1))
        Release.objects.filter(pk=b.pk).update(due=timezone.now()-timedelta(minutes=6))
        self.assertEqual(advance(b.pk).state, "待重新确认")

    def test_invalidated(self):
        b = self.make(self.a)
        self.a.data["body"] = "新正文"
        self.a.save()
        self.a.save_revision(user=self.owner)
        self.assertEqual(advance(b.pk).state, "已失效")
        with self.assertRaises(ValueError):
            self.make(self.a)

    def test_scope(self):
        self.login(self.reviewer)
        self.assertEqual(self.client.get(f"/article/{self.b.pk}/").status_code, 404)
        with self.assertRaises(PermissionDenied):
            plan(self.reviewer, {self.b.pk: self.b.latest_revision_id})
        b = plan(self.reviewer, {self.a.pk: self.a.latest_revision_id})
        Grant.objects.all().delete()
        self.assertEqual(advance(b.pk).state, "已失效")

    def test_unpublished_link(self):
        a = self.e
        a.data["body"] += f"[未发布]({self.d.url})"
        a.save()
        a.save_revision(user=self.owner)
        for action in ["提交", "通过"]:
            decide(self.owner, a.pk, a.latest_revision_id, action)
        with self.assertRaisesMessage(ValueError, "未发布"):
            self.make(a)
        self.assertFalse(Release.objects.exists())

    def test_image(self):
        with tempfile.TemporaryDirectory() as path, override_settings(MEDIA_ROOT=path):
            buf = io.BytesIO()
            Image.new("RGB", (12, 12)).save(buf, format="PNG")
            def upload(binary):
                return self.client.post("/upload/", {"category": "cases", "alt": "示例",
                    "rights": "自制", "file": SimpleUploadedFile("a.png", binary)})
            self.assertEqual(upload(b"<svg/>").status_code, 409)
            url = upload(buf.getvalue()).json()["path"]
            self.assertEqual(self.client.get(url)["Content-Type"], "image/webp")
            self.assertTrue(Asset.objects.get().original)

    def test_format(self):
        text = self.a.data["body"] + "\n<script>alert(1)</script>"
        data = self.client.post("/format/", {"body": text}).json()
        self.assertIn("<table>", data["html"])
        self.assertNotIn("<script>", data["html"])

    def test_offline_github(self):
        from .github import Blocked, GitHub
        calls = []
        pr = {"number": 3, "head": {"sha": "head"}, "base": {"ref": "main"},
              "state": "open", "mergeable": True}
        api = {"commits/main": {"sha": "base", "commit": {"tree": {"sha": "root"}}},
               "git/blobs": {"sha": "blob"}, "git/trees": {"sha": "tree"},
               "git/commits": {"sha": "head"}, "pulls": pr, "pulls/3": pr,
               "pulls/3/merge": {"merged": True, "sha": "merged"},
               "commits/head/check-runs": {"check_runs": []}}

        def fake(method, path, data=None):
            calls.append((method, path, data))
            return api.get(path)

        b = advance(self.make(self.a).pk)
        client = GitHub(fake)
        args = client.open_pr(b)
        self.assertEqual(args, (3, "head", "base"))
        with self.assertRaises(Blocked):
            client.merge(*args)
        api["commits/head/check-runs"]["check_runs"].append({
            "name": "geo-content-check", "app": {"slug": "github-actions"}, "conclusion": "success"})
        self.assertEqual(client.merge(*args), "merged")
        api["commits/main"]["sha"] = "merged"
        key = "actions/workflows/deploy.yml/runs?branch=main&head_sha=merged"
        api[key] = {"workflow_runs": [{"head_sha": "merged", "event": "push",
                        "head_branch": "main", "id": 2, "conclusion": "failure"}]}
        self.assertEqual(client.deployment("merged"), (2, "failure"))
        with self.assertRaises(Blocked):
            client.merge(*args)

    def test_calendar(self):
        b = self.make(self.a, due=timezone.now()+timedelta(minutes=10))
        month = timezone.localtime(b.due).strftime("%Y-%m")
        self.assertContains(self.client.get("/calendar/", {"month": month}), self.a.slug)
        self.assertNotContains(self.client.get("/calendar/", {"market": "未选市场"}), self.a.slug)
