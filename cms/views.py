import base64
import io
import time
from datetime import timedelta

import pyotp
import qrcode
from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.models import User
from django.db import transaction
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST

from .models import Attempt, Device, Event
from .contract import CATEGORIES
from .publishing import categories




def eligible(user):
    return user and user.is_active and (
        user.is_superuser or
        (settings.ALLOW_TEAM and user.groups.filter(name__in=["审核员", "编辑"]).exists())
    )


class Gate:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path_info.startswith("/api/v1/"):
            from django.urls import resolve, Resolver404
            from .machines import machine
            try:
                if resolve(request.path_info).func is machine:
                    return self.get_response(request)
            except Resolver404:
                pass
        user = request.user
        if request.path_info not in {"/login/", "/admin/login/", "/verify/", "/logout/"}:
            if not user.is_authenticated or not eligible(user) or not Device.objects.filter(
                user=user, generation=request.session.get("verified"), last_step__gte=0
            ).exists():
                return redirect("/login/")
            if request.path_info.startswith(("/admin/", "/audit/")) and not user.is_superuser:
                return HttpResponseForbidden()
        response = self.get_response(request)
        response["Cache-Control"] = "private, no-store"
        return response


def limited(request, identity):
    now = timezone.now()
    for value, maximum in [(request.META["REMOTE_ADDR"], 40), (identity, 8)]:
        key = salted_hmac("login", value, algorithm="sha256").hexdigest()
        with transaction.atomic():
            bucket, _ = Attempt.objects.select_for_update().get_or_create(
                key=key, defaults={"until": now + timedelta(minutes=5)})
            if bucket.until <= now:
                bucket.count = 0
                bucket.until = now + timedelta(minutes=5)
            if bucket.count >= maximum:
                Event.objects.create(action="登录限流")
                return True
            bucket.count += 1
            bucket.save()
    return False


@sensitive_post_parameters()
def signin(request):
    if request.method == "POST":
        name = request.POST.get("username", "").strip()
        if limited(request, "password:" + name.casefold()):
            return HttpResponse("尝试过多，五分钟后重试", status=429)
        user = authenticate(request, username=name, password=request.POST.get("password"))
        if eligible(user):
            device, _ = Device.objects.get_or_create(user=user)
            request.session.flush()
            request.session.update({
                "pending": user.pk, "gen": device.generation,
                "proof": user.get_session_auth_hash(), "expires": time.time() + 300,
            })
            if not device.encrypted:
                request.session["seed"] = settings.CIPHER.encrypt(pyotp.random_base32().encode()).decode()
            return redirect("/verify/")
        Event.objects.create(action="密码或身份验证失败")
    return render(request, "desk.html", {"stage": "login", "error": request.method == "POST"})


@sensitive_post_parameters()
@transaction.atomic
def verify(request):
    session = request.session
    if session.get("expires", 0) <= time.time():
        return redirect("/login/")
    user = User.objects.filter(pk=session["pending"]).first()
    if not eligible(user) or not constant_time_compare(session["proof"], user.get_session_auth_hash()):
        return redirect("/login/")
    device = Device.objects.select_for_update().get(user=user)
    enrolling = not device.encrypted
    if device.generation != session["gen"] or enrolling != ("seed" in session):
        return redirect("/login/")
    token = session["seed"].encode() if enrolling else bytes(device.encrypted)
    otp = pyotp.TOTP(settings.CIPHER.decrypt(token).decode())
    context = {"stage": "verify"}
    if request.method == "POST":
        if limited(request, f"otp:{user.pk}"):
            return HttpResponse("尝试过多，五分钟后重试", status=429)
        now = timezone.now()
        step = otp.timecode(now)
        code = request.POST.get("code", "")
        if step > device.last_step and code.isascii() and otp.verify(code, for_time=now):
            device.encrypted = token
            device.last_step = step
            device.save()
            session.flush()
            login(request, user)
            session["verified"] = device.generation
            Event.objects.create(actor=user.pk, action="绑定并登录" if enrolling else "登录")
            return redirect("/")
        Event.objects.create(actor=user.pk, action="动态码验证失败")
        context["error"] = True
    if enrolling:
        buf = io.BytesIO()
        qrcode.make(otp.provisioning_uri(user.username, issuer_name="Geo CMS")).save(buf, "PNG")
        context["qr"] = base64.b64encode(buf.getvalue()).decode()
    return render(request, "desk.html", context)


@require_POST
def signout(request):
    if request.user.is_authenticated:
        Event.objects.create(actor=request.user.pk, action="退出")
    logout(request)
    return redirect("/login/")


def scopes(user):
    allowed = categories(user, True)
    return {key: title for key, title in CATEGORIES.items() if key in allowed}


@require_POST
def review(request, category):
    if category not in scopes(request.user):
        Event.objects.create(actor=request.user.pk, action="拒绝越权审核")
        return HttpResponseForbidden("无此栏目审核权")
    Event.objects.create(actor=request.user.pk, action="模拟审核通过 " + category)
    return render(request, "desk.html", {"sections": scopes(request.user), "passed": CATEGORIES[category]})


def audit(request):
    return render(request, "desk.html", {"stage": "audit", "events": Event.objects.order_by("-pk")[:100]})
