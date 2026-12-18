from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from cms.models import Device, Event


class Command(BaseCommand):
    help = "核验本人后撤销设备和会话，随后用 changepassword 设置新密码"

    def add_arguments(self, parser):
        parser.add_argument("username")

    @transaction.atomic
    def handle(self, username, **options):
        try:
            user = User.objects.select_for_update().get(username=username)
        except User.DoesNotExist:
            raise CommandError("账号不存在")
        device, _ = Device.objects.select_for_update().get_or_create(user=user)
        device.generation += 1
        device.last_step = -1
        device.encrypted = b""
        device.save()
        user.set_unusable_password()
        user.save(update_fields=["password"])
        Event.objects.create(actor=user.pk, action="维护重置，已停用密码")
