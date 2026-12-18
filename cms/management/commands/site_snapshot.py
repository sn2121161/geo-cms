import json

from django.core.management.base import BaseCommand, CommandError

from cms.models import SiteState
from cms.site_config import defaults, snapshot


class Command(BaseCommand):
    help = "输出当前已确认的演练配置到标准输出"

    def add_arguments(self, parser):
        parser.add_argument("--sample", action="store_true")

    def handle(self, sample, **options):
        if sample:
            config = defaults(True)
        else:
            state = SiteState.objects.select_related("preview").filter(pk=1).first()
            if not state or not state.preview:
                raise CommandError("尚未确认应用配置")
            config = state.preview.config
        self.stdout.write(json.dumps(snapshot(config), sort_keys=True, indent=2, ensure_ascii=False))
