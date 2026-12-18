"""Transactional inbox. Only the separately authorized dispatcher may contact providers."""
import base64
import hashlib
import hmac
import json
import os
import re
import time
from datetime import timedelta

import requests
from django.conf import settings
from django.core.mail.backends.smtp import EmailBackend
from django.core.mail import EmailMessage
from django.core.validators import validate_email
from django.db import transaction
from django.utils import timezone

from .models import ChannelRule, Delivery, Notice, User

KINDS = ("文章待审", "审核结果", "法规变更", "高影响法规", "发布异常", "采集异常", "资源预警", "任务暂停", "专题复核")
CHANNELS = {"email": "邮件", "feishu": "飞书"}


def allowed(user, kind, category):
    if not user.is_active:
        return False
    if user.is_superuser:
        return True
    if not settings.ALLOW_TEAM:
        return False
    if kind == "高影响法规":
        from .publishing import categories
        return bool(categories(user, review=True))
    if kind in ("文章待审", "审核结果"):
        from .publishing import categories
        return category in categories(user, review=kind == "文章待审")
    return False


@transaction.atomic
def notify(key, kind, subject, path, category="", owner=None, sample=False):
    if kind not in KINDS or not path.startswith("/") or path.startswith("//"):
        raise ValueError("通知类型或入口无效")
    recipients = User.objects.filter(is_active=True)
    if owner and allowed(owner, kind, category):
        recipients = recipients.filter(pk=owner.pk)
    elif kind not in ("文章待审", "高影响法规"):
        recipients = recipients.filter(is_superuser=True)
    rule = ChannelRule.objects.filter(kind=kind).first()
    for user in recipients:
        if not allowed(user, kind, category):
            continue
        notice, created = Notice.objects.get_or_create(
            key=key, recipient=user, defaults=dict(kind=kind, subject=subject, path=path,
                                                   category=category, sample=sample))
        if created and rule and not sample:
            for name in CHANNELS:
                if getattr(rule, name):
                    Delivery.objects.create(notice=notice, channel=name)


def send_email(user, text):
    address = user.email
    validate_email(address)
    backend = EmailBackend(host=os.environ["CMS_SMTP_HOST"], port=int(os.getenv("CMS_SMTP_PORT", "587")),
                           username=os.environ["CMS_SMTP_USER"], password=os.environ["CMS_SMTP_PASSWORD"],
                           use_tls=True, use_ssl=False, timeout=10)
    msg = EmailMessage("内容运营中心提醒", text, os.environ["CMS_MAIL_FROM"], [address], connection=backend)
    if msg.send() != 1:
        raise ValueError("投递失败")


def send_feishu(user, text):
    config = json.loads(os.environ["CMS_FEISHU_ROUTES"])[str(user.pk)]
    hook = config["hook"]
    if not re.fullmatch(r"https://open\.feishu\.cn/open-apis/bot/v2/hook/[A-Za-z0-9-]+", hook):
        raise ValueError("无效机器人地址")
    stamp = str(int(time.time()))
    secret = config["secret"]
    if not secret:
        raise ValueError("签名未配置")
    signature = hmac.new(f"{stamp}\n{secret}".encode(), b"", hashlib.sha256).digest()
    body = dict(timestamp=stamp, sign=base64.b64encode(signature).decode(),
                msg_type="text", content={"text": text})
    with requests.Session() as session:
        session.trust_env = False
        response = session.post(hook, json=body, timeout=10, allow_redirects=False)
        if response.status_code != 200 or response.json().get("code") != 0:
            raise ValueError("飞书未确认")


def recover():
    Delivery.objects.filter(state="投递中", updated__lt=timezone.now()-timedelta(minutes=5)).update(
        state="待核对", error="回执未知，请先核实收件情况")


def enabled(channel):
    return not settings.LOCAL and os.getenv("CMS_ENABLE_"+channel.upper()) == "1"


def pending():
    channels = [channel for channel in CHANNELS if enabled(channel)]
    return Delivery.objects.filter(state="待投递", notice__sample=False, channel__in=channels,
                                   notice__created__gt=timezone.now()-timedelta(days=30)).order_by("pk")


def deliver(pk):
    now = timezone.now()
    with transaction.atomic():
        row = Delivery.objects.select_for_update().get(pk=pk)
        if row.state != "待投递":
            return
        notice = row.notice
        user = notice.recipient
        if not allowed(user, notice.kind, notice.category):
            row.state, row.error = "已取消", "收件权限已变化"
        elif not notice.sample and not ChannelRule.objects.filter(
                kind=notice.kind, **{row.channel: True}).exists():
            row.state, row.error = "已取消", "渠道已停用"
        elif not notice.sample and not enabled(row.channel):
            return
        else:
            row.state, row.attempts = "投递中", row.attempts + 1
        row.updated = now
        row.save()
    if row.state != "投递中":
        return
    state, error = "已投递", ""
    try:
        if notice.sample:
            state = "模拟成功"
        else:
            text = f"内容运营中心 · {notice.kind}\n{notice.subject}\n{settings.WAGTAILADMIN_BASE_URL}{notice.path}"
            {"email": send_email, "feishu": send_feishu}[row.channel](user, text)
    except (requests.Timeout, TimeoutError):
        state, error = "待核对", "回执超时，请先核实收件情况"
    except Exception:
        state, error = "失败", "未确认送达，请检查渠道授权和收件配置"
    Delivery.objects.filter(pk=pk, state="投递中", attempts=row.attempts).update(
        state=state, error=error, updated=timezone.now())
