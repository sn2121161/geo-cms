import time

from django.core.management.base import BaseCommand

from cms.publishing import tick


class Command(BaseCommand):
    help = "处理到期的本地演练批次，无网络操作"

    def add_arguments(self, parser):
        parser.add_argument("--watch", action="store_true")

    def handle(self, watch, **options):
        while True:
            tick()
            if not watch:
                return
            time.sleep(15)
