import json

from django.core.management.base import BaseCommand

from cms.laws import public_laws


class Command(BaseCommand):
    help = "仅输出通过人工核实的公开法规字段"

    def handle(self, **options):
        self.stdout.write(json.dumps(public_laws(), sort_keys=True, ensure_ascii=False, indent=2))
