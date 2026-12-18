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
        call_command("clearsessions")
        from django.db import transaction
        from cms.evidence import lock_quota
        from cms.models import Law, LawCheck, Evidence
        with transaction.atomic():
            lock_quota()
            Law.objects.filter(deleted_at__lte=now - timedelta(days=30)).delete()
            Evidence.objects.filter(lawversion__isnull=True).delete()
            LawCheck.objects.filter(created__lte=now - timedelta(days=30)).delete()
