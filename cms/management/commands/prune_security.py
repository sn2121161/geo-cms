from datetime import timedelta

from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.utils import timezone

from cms.models import Attempt, Event


class Command(BaseCommand):
    def handle(self, **options):
        now = timezone.now()
        Attempt.objects.filter(until__lte=now).delete()
        Event.objects.filter(created__lte=now - timedelta(days=30)).delete()
        from cms.models import Notice, Transfer, Workflow
        cutoff = now - timedelta(days=30)
        Notice.objects.filter(created__lte=cutoff).delete()
        Transfer.objects.filter(created__lte=cutoff).delete()
        Workflow.objects.filter(created__lte=cutoff, state__in=["已送审", "结束"]).delete()
        call_command("clearsessions")
        from django.db import transaction
        from cms.evidence import lock_quota
        from cms.models import Law, LawCheck, Evidence
        with transaction.atomic():
            lock_quota()
            Law.objects.filter(deleted_at__lte=now - timedelta(days=30)).delete()
            Evidence.objects.filter(lawversion__isnull=True).delete()
            LawCheck.objects.filter(created__lte=now - timedelta(days=30)).delete()
