"""Prepare a reviewable synthetic workflow without running a provider."""
import secrets

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from cms import jobs
from cms.models import Article, User, Worker, Workflow
from worker.runner import sample


class Command(BaseCommand):
    help = "用合成退回稿演练六步流程，仅生成待核对成果"

    @transaction.atomic
    def handle(self, **options):
        article = Article.objects.filter(slug="demo-5", status="已退回", baseline="").first()
        if not settings.LOCAL or not article or "合成演示" not in article.data["meta"]["tags"]:
            raise CommandError("需要隔离演练库及 demo_content 的合成退回稿")
        if Workflow.objects.filter(article=article).exists():
            return
        if any(r.tool != "demo" for r in jobs.roles()):
            raise CommandError("仅支持全离线模板")
        if jobs.Job.objects.filter(state__in=["运行", "排队"]).exists():
            raise CommandError("请勿与其他任务混用")
        owner = User.objects.filter(is_superuser=True, is_active=True).first()
        worker = Worker.objects.create(name="离线演练 · 无凭据", kind="mac", roles=list(jobs.PROMPTS))
        flow = jobs.launch(owner, article, article.topics.first(), "mac")
        for stage in flow.plan:
            task = jobs.claim(worker, ["demo"], secrets.token_hex())
            job = flow.jobs.get(pk=task["id"])
            jobs.complete(job, dict(sample(task), lease=task["lease"]), secrets.token_hex())
        worker.revoked = jobs.timezone.now()
        worker.save()
        self.stdout.write(f"/ai/{flow.pk}/")
