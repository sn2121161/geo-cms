import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from cms.evidence import poll_sources


class Command(BaseCommand):
    help = "仅检查已允许且到期的法规来源"

    def add_arguments(self, parser):
        parser.add_argument("--watch", action="store_true")

    def handle(self, watch, **options):
        while True:
            close_old_connections()
            poll_sources()
            if not watch:
                return
            time.sleep(60)
