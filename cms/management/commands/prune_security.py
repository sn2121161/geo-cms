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
