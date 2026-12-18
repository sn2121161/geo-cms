import io
import secrets
import sqlite3
import tempfile
import zipfile
from datetime import timedelta
from pathlib import Path

from django.contrib.auth.models import User, Group
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, TransactionTestCase, Client, override_settings
from django.utils import timezone

from worker.runner import sample
from worker.storage import receive, verify

from . import jobs, machines
from .models import Article, Asset, Device, Job, Transfer, Worker, Workflow


def pair(name, kind="mac", roles=None):
    worker = Worker(name=name, kind=kind, roles=roles or list(jobs.PROMPTS))
    code = machines.issue(worker)
    client = Client(enforce_csrf_checks=True)
    result = client.post("/api/v1/pair", {"code": code}, content_type="application/json")
    token = result.json()["token"]
    client.defaults.update(HTTP_AUTHORIZATION="Bearer " + token)
    return client, worker, code


def post(client, route, **data):
    return client.post("/api/v1/" + route, data, content_type="application/json",
                       HTTP_IDEMPOTENCY_KEY=secrets.token_hex(16))


def login(client, user):
    Device.objects.create(user=user, last_step=1)
    client.force_login(user)
    session = client.session
    session["verified"] = 0
    session.save()


@override_settings(ALLOW_TEAM=True)
class WorkerTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_superuser("owner")
        call_command("demo_content")
        cls.article = Article.objects.get(status="已退回")

    def setUp(self):
        login(self.client, self.user)
        self.mac, self.worker, self.code = pair("one")

    def test_permissions(self):
        self.assertEqual(post(self.mac, "pair", code=self.code).status_code, 401)
        self.assertEqual(post(self.mac, "backups").status_code, 403)
        self.assertEqual(self.mac.get("/api/v1/backups/1/stream").status_code, 403)
        self.assertEqual(self.mac.post("/schedule/").status_code, 302)
        self.assertEqual(self.mac.post("/ai/").status_code, 302)
        self.assertEqual(post(self.client, "jobs/claim", tools=["demo"]).status_code, 401)
        self.assertEqual(post(self.mac, "jobs/claim", tools=["shell"]).status_code, 422)
        self.assertEqual(post(self.mac, "status").status_code, 200)
        reviewer = User.objects.create_user("reviewer")
        reviewer.groups.add(Group.objects.create(name="审核员"))
        login(self.client, reviewer)
        self.assertEqual(self.client.post("/ai/", {"action": "确认备份"}).status_code, 403)

    def test_manual_and_review(self):
        response = self.client.post("/ai/", dict(action="指派", article=self.article.pk,
                                                 version=self.article.latest_revision_id))
        self.assertEqual(response.status_code, 302)
        flow = Workflow.objects.get()
        for i in range(6):
            task = post(self.mac, "jobs/claim", tools=["demo"]).json()
            self.assertNotIn("facts", task["context"])
            route = f"jobs/{task['id']}/"
            self.assertEqual(post(self.mac, route+"heartbeat", lease=task["lease"], progress=25).status_code, 200)
            data = dict(sample(task), lease=task["lease"])
            for _ in range(2):
                result = self.mac.post("/api/v1/"+route+"result", data, content_type="application/json",
                                       HTTP_IDEMPOTENCY_KEY="same")
                self.assertEqual(result.status_code, 200)
            self.assertEqual(post(self.mac, route+"result", **data).status_code, 409)
            if not i:
                self.assertEqual(post(self.mac, "jobs/claim", tools=["demo"]).status_code, 204)
                self.client.post(response.url, dict(action="确认选题", last=task["id"]))
        self.assertContains(self.client.get(response.url), "待人工审核")
        self.article.refresh_from_db()
        self.assertEqual(self.article.latest_revision_id, flow.revision_id)
        self.client.post(response.url, dict(action="送审", last=task["id"]))
        self.article.refresh_from_db()
        self.assertEqual(self.article.status, "待审")
        self.assertIn("合成演练修订", self.article.data["body"])
        self.assertNotEqual(self.article.latest_revision_id, flow.revision_id)

    def test_offline_server_serial_and_scope(self):
        for _ in range(2):
            jobs.launch(self.user, self.article, self.article.topics.first(), "server")
        self.assertEqual(post(self.mac, "jobs/claim", tools=["demo"]).status_code, 204)
        for name, role, status in [("wrong", "配图", 204), ("first", "选题", 200), ("second", "选题", 204)]:
            client, _, _ = pair(name, "server", [role])
            self.assertEqual(post(client, "jobs/claim", tools=["demo"]).status_code, status)
        self.assertEqual(Job.objects.filter(state="运行").count(), 1)

    def test_late_result_and_revocation(self):
        flow = jobs.launch(self.user, self.article, None)
        task = post(self.mac, "jobs/claim", tools=["demo"]).json()
        Job.objects.update(until=timezone.now()-timedelta(seconds=1))
        self.assertEqual(post(self.mac, f"jobs/{task['id']}/result", lease=task["lease"], **sample(task)).status_code, 409)
        jobs.advance(self.user, flow.pk, "已核对费用，重试", task["id"])
        self.assertEqual(post(self.mac, "jobs/claim", tools=["demo"]).status_code, 200)
        self.client.post("/ai/", dict(action="停用", worker=self.worker.pk))
        self.assertEqual(post(self.mac, "status").status_code, 401)
        self.assertEqual(Job.objects.filter(state="待核对").count(), 2)

    def test_claim_idempotency_and_rotation(self):
        jobs.launch(self.user, self.article, None)
        def claim(tools):
            return self.mac.post("/api/v1/jobs/claim", dict(tools=tools), content_type="application/json",
                                 HTTP_IDEMPOTENCY_KEY="repeat")
        self.assertEqual(claim(["demo"]).json(), claim(["demo"]).json())
        self.assertEqual(claim(["codex"]).status_code, 409)
        self.client.post("/ai/", dict(action="轮换", worker=self.worker.pk))
        self.assertEqual(post(self.mac, "status").status_code, 401)

    def test_no_overwrite(self):
        flow = jobs.launch(self.user, self.article, None, specialist="编辑")
        task = post(self.mac, "jobs/claim", tools=["demo"]).json()
        self.article.data["body"] = "人工修改"
        self.article.save()
        self.article.save_revision(user=self.user)
        post(self.mac, f"jobs/{task['id']}/result", lease=task["lease"], **sample(task))
        self.assertEqual(flow.jobs.get().state, "待核对")
        with self.assertRaises(ValueError):
            jobs.advance(self.user, flow.pk, "送审", task["id"])
        self.article.refresh_from_db()
        self.assertEqual(self.article.data["body"], "人工修改")

    def test_retry_auto_and_cost(self):
        jobs.roles()
        jobs.Role.objects.filter(name="法规").update(tool="codex", cents=2)
        flow = jobs.launch(self.user, self.article, self.article.topics.first())
        task = post(self.mac, "jobs/claim", tools=["demo"]).json()
        post(self.mac, f"jobs/{task['id']}/result", lease=task["lease"], ok=False)
        jobs.advance(self.user, flow.pk, "已核对费用，重试", task["id"])
        task = post(self.mac, "jobs/claim", tools=["demo"]).json()
        post(self.mac, f"jobs/{task['id']}/result", lease=task["lease"], **sample(task))
        task = post(self.mac, "jobs/claim", tools=["codex"]).json()
        post(self.mac, f"jobs/{task['id']}/result", lease=task["lease"], ok=True, cents=2, text="测试")
        flow.refresh_from_db()
        self.assertEqual(flow.state, "待核对")
        self.assertEqual(flow.jobs.count(), 3)


class BackupTests(TransactionTestCase):
    def test_three_paths(self):
        with tempfile.TemporaryDirectory() as folder, override_settings(MEDIA_ROOT=folder):
            folder = Path(folder).resolve()
            owner = User.objects.create_superuser("owner")
            login(self.client, owner)
            call_command("demo_content")
            call_command("demo_laws")
            (folder / "fixture.webp").write_bytes(b"fixture")
            Asset.objects.create(path="/fixture.webp", image="fixture.webp")
            client, worker, _ = pair("receiver", "backup")
            self.assertEqual(post(client, "jobs/claim", tools=["demo"]).status_code, 403)
            self.assertEqual(post(client, "backups", confirmed=True, origin="Mac", estimate=10).status_code, 409)
            self.assertFalse(Transfer.objects.exists())
            for origin in ("Mac", "Codex", "后台"):
                post(client, "backups/ready", free=10**12)
                size = post(client, "backups/estimate").json()["estimate"]
                if origin == "后台":
                    self.assertContains(self.client.get("/ai/"), "确认备份")
                    self.client.post("/ai/", dict(action="确认备份", worker=worker.pk, estimate=size, key="manual"))
                else:
                    self.assertEqual(post(client, "backups", origin=origin, confirmed=True, estimate=size).status_code, 200)
                item = Transfer.objects.get(origin=origin)
                route = f"backups/{item.pk}/"
                resp = client.get("/api/v1/"+route+"stream")
                self.assertEqual(resp.status_code, 200)
                if origin == "Codex":
                    next(iter(resp.streaming_content))
                    resp.close()
                    item.refresh_from_db()
                    self.assertEqual(item.state, "中断或过期")
                    continue
                raw = b"".join(resp.streaming_content)
                resp.close()
                self.assertEqual(client.get("/api/v1/"+route+"stream").status_code, 409)
                self.assertEqual(post(client, route+"finish", checksum="bad").status_code, 409)

                def api(path, data=None, stream=False):
                    if stream:
                        return io.BytesIO(raw)
                    self.assertEqual(post(client, path, **data).status_code, 200)

                path = receive(api, item.pk, size, folder/"copies")
                item.refresh_from_db()
                self.assertEqual(item.state, "成功")
                self.assertEqual(verify(path)["checksum"], item.checksum)
                with zipfile.ZipFile(path) as z:
                    self.assertEqual(z.read("media/fixture.webp"), b"fixture")
                    if connection.vendor == "sqlite":
                        db = sqlite3.connect(":memory:")
                        db.executescript(z.read("database.sql").decode())
                        self.assertEqual(db.execute("select count(*) from cms_article").fetchone()[0], 5)
                        self.assertEqual(db.execute("pragma integrity_check").fetchone()[0], "ok")
                        db.close()
                    else:
                        self.assertTrue(z.read("database.dump").startswith(b"PGDMP"))
            self.assertEqual(len(list((folder/"copies").glob("*.zip"))), 2)

    def test_broken_download(self):
        with tempfile.TemporaryDirectory() as folder:
            calls = []
            def api(path, data=None, stream=False):
                if stream:
                    return io.BytesIO(b"truncated")
                calls.append(data)
            with self.assertRaises(zipfile.BadZipFile):
                receive(api, 1, 100, Path(folder).resolve())
            self.assertEqual(calls, [{"failed": True}])
            self.assertFalse(list(Path(folder).glob("*.zip")))
