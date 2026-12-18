import json
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from . import evidence
from .laws import match, public_laws
from .models import Article, Device, Evidence, Grant, Law, LawVersion


@override_settings(ALLOW_TEAM=True, LOCAL=True)
class LawTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_superuser("demo")
        call_command("demo_content")
        call_command("demo_laws")
        cls.law = Law.objects.get(slug="demo-rule-1")
        cls.path = f"/laws/{cls.law.pk}/"

    def setUp(self):
        self.login(self.owner)

    def login(self, user):
        Device.objects.create(user=user, last_step=1)
        self.client.force_login(user)
        session = self.client.session
        session["verified"] = 0
        session.save()

    def test_search(self):
        v = self.law.versions.last()
        self.assertEqual(match("ＤＥＭＯ－０１／２０２６",v)[0],0)
        self.assertEqual(match("园林",v)[0],1)
        self.assertEqual(match("核对码",v)[0],3)
        other = Law.objects.get(slug="demo-rule-2").versions.last()
        self.assertIsNone(match("cycl", other))
        self.assertTrue(match("recycling", other))
        self.assertContains(self.client.get("/laws/", {"applies":"2027-06-01","market":"示例区甲",
                            "product":"园林机械","q":"第八条"}), "匹配 2 个版本")
        self.assertContains(self.client.get(self.path), "铭牌增加样例核对码")
        self.assertContains(self.client.get(self.path), "包装标识核对")

    def test_private_and_public(self):
        payload = json.dumps(public_laws(), ensure_ascii=False)
        for marker in ("松针蓝图","青杉测试","evidence","note","reviewer"):
            self.assertNotIn(marker, payload)
        self.assertIn("Recycling label",payload)
        self.assertIn("2027-01-01",payload)
        self.assertIn("2026-07-01",payload)

    def test_decision(self):
        version = self.law.versions.last()
        old = self.law.versions.get(decision="已批准")
        data = {"action":"批准","version":version.pk, "state":"待核实","summary":"变更说明",
                "form":"整合文本","events":"修订 | 待核实 | 第七条 | 附件", "note":"内部建议"}
        self.assertEqual(self.client.post(self.path+"action/",data).status_code,409)
        data["confirm"]="on"
        self.assertEqual(self.client.post(self.path+"action/",data).status_code,302)
        self.assertEqual(self.client.post(self.path+"action/",data).status_code,409)
        old.refresh_from_db()
        self.assertEqual(old.decision,"历史版本")
        self.assertEqual(public_laws()["laws"][0]["versions"][0]["summary"],"变更说明")
        self.assertNotIn("内部建议",str(public_laws()))
        self.assertNotIn("青杉测试",str(public_laws()))

    def test_failure_keeps_verified(self):
        before=public_laws()
        with patch.dict("os.environ", {"CMS_LAW_HOSTS":""}):
            for _ in range(2):
                r = self.client.post(f"/api/v1/laws/{self.law.pk}/check", HTTP_IDEMPOTENCY_KEY="test")
                self.assertIn("失败",r.json()["result"])
        self.assertEqual(self.law.checks.filter(task_key__isnull=False).count(),1)
        self.assertEqual(before,public_laws())

    def test_html(self):
        count = self.law.versions.count()
        for raw in (b"<main>Book <b>title</b></main>", b"<main>Book title</main>"):
            record = evidence.ingest(self.law,raw,self.law.source)
        self.assertEqual(record.result,"仅格式变化")
        self.assertEqual(self.law.versions.count(),count+1)

    def test_quota(self):
        old = self.law.versions.get(decision="历史版本")
        self.assertFalse(old.evidence.online)
        self.assertEqual(self.client.get(f"/laws/evidence/{old.pk}/").status_code,404)
        before = evidence.usage()
        evidence.ingest(self.law,b"A"*20,self.law.source)
        evidence.ingest(self.law,b"B"*20,self.law.source)
        first = Evidence.objects.get(pk=evidence.hashlib.sha256(b"A"*20).hexdigest())
        # Make ordering deterministic even when preloaded versions are older.
        Evidence.objects.filter(pk=first.pk).update(accessed=timezone.now()-timedelta(days=60))
        with patch.object(evidence,"CAP",before+40):
            evidence.ingest(self.law,b"C"*20,self.law.source)
            first.refresh_from_db()
            self.assertFalse(first.online)
            self.assertIsNone(first.payload)
            self.assertTrue(first.lawversion_set.exists())
            self.assertLessEqual(evidence.usage(),before+40)

    def test_dedup_and_size(self):
        initial = evidence.usage()
        for law in Law.objects.all():
            evidence.ingest(law,b"Shared",law.source)
        self.assertEqual(evidence.usage(),initial+6)
        with patch.object(evidence,"MAX_FILE",5):
            with self.assertRaises(ValueError):
                evidence.bounded([b"abc",b"def"])
        with patch.object(evidence,"RESERVE",10**20):
            with self.assertRaises(ValueError):
                evidence.ingest(self.law,b"Rejected",self.law.source)
        self.assertEqual(evidence.usage(),initial+6)

    def test_trash(self):
        count = Article.objects.count()
        self.client.post(self.path+"action/",{"action":"回收"})
        self.assertEqual(len(public_laws()["laws"]),2)
        self.client.post(self.path+"action/",{"action":"恢复"})
        self.assertEqual(len(public_laws()["laws"]),3)
        Law.objects.filter(pk=self.law.pk).update(deleted_at=timezone.now()-timedelta(days=31))
        call_command("prune_security")
        self.assertFalse(LawVersion.objects.filter(law_id=self.law.pk).exists())
        self.assertEqual(Article.objects.count(),count)

    def test_permissions(self):
        user=User.objects.create_user("reviewer")
        user.groups.add(Group.objects.create(name="审核员"))
        Grant.objects.create(user=user,category="guides")
        self.login(user)
        self.assertNotContains(self.client.get(self.path),"包装标识核对")
        self.assertEqual(self.client.post(self.path+"action/",{"action":"回收"}).status_code,403)
        self.assertEqual(self.client.post("/laws/",{}).status_code,403)

    def test_private_network_block(self):
        with patch.dict("os.environ",{"CMS_LAW_HOSTS":"127.0.0.1"}):
            with self.assertRaises(ValueError):
                evidence.fetch("https://127.0.0.1/sample")

    def test_shared_history_restore(self):
        old = self.law.versions.get(decision="历史版本")
        raw = "第七条　设备铭牌应列明批次编号。\n示例修订 1。\n受限证据词：松针蓝图。".encode()
        count = self.law.versions.count()
        record = evidence.ingest(self.law, raw, self.law.source)
        self.assertEqual(record.result, "原件已恢复")
        self.assertEqual(self.law.versions.count(), count)
        response = self.client.get(f"/laws/evidence/{old.pk}/")
        self.assertEqual(response.content, raw)
        self.assertIn("attachment", response["Content-Disposition"])
        other = Law.objects.get(slug="demo-rule-3")
        evidence.ingest(other, raw, other.source)
        response = self.client.post(self.path+"action/", {"action":"下线", "version": old.pk})
        self.assertEqual(response.status_code, 409)
        self.assertTrue(old.evidence.online)

    def test_due_sources_and_failure(self):
        law = self.law
        law.frequency = "每周"
        law.next_check = timezone.now()
        law.save()
        before = law.checks.count()
        with patch.dict("os.environ", {"CMS_LAW_HOSTS":""}):
            call_command("check_laws")
            call_command("check_laws")
        law.refresh_from_db()
        self.assertGreater(law.next_check, timezone.now()+timedelta(days=6))
        self.assertEqual(law.checks.count(), before+1)
        self.assertIn("失败", law.checks.last().result)


class QuotaConcurrencyTests(TransactionTestCase):
    def test_three_writers(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from django.db import connections, transaction

        # A shared in-memory SQLite test DB uses table locks without busy waits.
        # Run this case on disk-backed SQLite or the CI PostgreSQL database.
        db = connections["default"]
        if db.vendor == "sqlite" and db.creation.is_in_memory_db(db.settings_dict["NAME"]):
            self.skipTest("requires a file-backed SQLite database or PostgreSQL")
        barrier = Barrier(3)

        def write(i):
            try:
                barrier.wait(timeout=10)
                with transaction.atomic():
                    evidence.lock_quota()
                    raw = bytes([65+i])*80
                    evidence.store(raw, evidence.hashlib.sha256(raw).hexdigest())
            finally:
                connections.close_all()

        with patch.object(evidence, "CAP", 160), ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(write, range(3)))
        self.assertEqual(evidence.usage(), 160)
        self.assertEqual(sum(len(x.payload) for x in Evidence.objects.filter(online=True)), 160)
