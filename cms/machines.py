import secrets
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.http import HttpResponse, JsonResponse, StreamingHttpResponse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from rest_framework.decorators import api_view, authentication_classes, permission_classes, parser_classes
from rest_framework.parsers import JSONParser

from . import jobs, transfers
from .contract import sha
from .models import Event, Job, Transfer, Worker
from .views import limited


@transaction.atomic
def issue(worker):
    disable(worker)
    code = secrets.token_urlsafe(24)
    worker.revoked = None
    worker.pairing = sha(code)
    worker.expires = timezone.now() + timedelta(minutes=5)
    worker.save()
    return f"{worker.pk}.{code}"


@transaction.atomic
def disable(worker):
    worker.digest = worker.pairing = worker.destination = ""
    worker.seen = None
    worker.revoked = timezone.now()
    worker.save()
    for job in Job.objects.select_for_update().filter(worker=worker, state="运行"):
        jobs.pause(job, "设备已停用，请核对费用")
    Transfer.objects.filter(worker=worker, state__in=transfers.ACTIVE).update(state="中断或过期")


def reply(status):
    return HttpResponse(status=status)


def backup(worker, action, data, key, pk):
    transfers.expire()
    if action == "ready":
        free = data.get("free")
        if type(free) != int or not 0 <= free < 2**63:
            return reply(422)
        worker.free = free
        worker.destination = "~/Library/Application Support/geo-worker/backups"
        worker.save()
        current = Transfer.objects.filter(worker=worker, state="待领取").first()
        return JsonResponse({"request": current.pk if current else None,
                             "estimate": current.estimate if current else None})
    if action == "estimate":
        return JsonResponse({"estimate": transfers.estimate()})
    if action == "backups":
        if not key or data.get("origin") not in ("Mac", "Codex") or data.get("confirmed") is not True:
            return reply(422)
        item = transfers.request_copy(worker, data["origin"], key, data.get("estimate"))
        return JsonResponse(dict(id=item.pk, state=item.state))
    item = Transfer.objects.select_for_update().get(worker=worker, pk=pk)
    if action == "stream" and item.state == "待领取":
        item.state = "传输"
        item.until = timezone.now() + timedelta(hours=2)
        item.save()
        return StreamingHttpResponse(transfers.stream(item), content_type="application/zip")
    if action == "finish":
        if data.get("failed") is True and item.state in transfers.ACTIVE:
            item.state = "中断或过期"
            item.save()
            return reply(200)
        if (item.state in ("待校验", "成功") and data.get("checksum") == item.checksum
                and data.get("size") == item.size and type(data.get("count")) is int
                and data["count"] == item.count):
            item.state, item.count = "成功", data["count"]
            item.save()
            return reply(200)
    return reply(409)


@transaction.atomic
def dispatch(request, action, pk):
    data = request.data if request.method == "POST" else {}
    if not isinstance(data, dict) or (action == "stream") != (request.method == "GET"):
        return reply(422)
    now = timezone.now()
    if action == "pair":
        if limited(request, "pair:" + request.META["REMOTE_ADDR"]):
            return reply(429)
        wid, code = str(data.get("code")).split(".", 1)
        worker = Worker.objects.select_for_update().get(pk=int(wid), revoked=None, expires__gt=now)
        if not constant_time_compare(worker.pairing, sha(code)):
            return reply(401)
        token = secrets.token_urlsafe(36)
        worker.digest, worker.pairing, worker.expires = sha(token), "", None
        worker.save()
        Event.objects.create(action=f"配对设备 {worker.pk}")
        return JsonResponse({"token": f"{worker.pk}.{token}", "kind": worker.kind})
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return reply(401)
    wid, token = auth[7:].split(".", 1)
    worker = Worker.objects.select_for_update().get(pk=int(wid), revoked=None)
    if not constant_time_compare(worker.digest, sha(token)):
        return reply(401)
    if now >= worker.window + timedelta(minutes=1):
        worker.window, worker.calls = now, 0
    if worker.calls >= 60:
        return HttpResponse(status=429, headers={"Retry-After": "60"})
    worker.calls += 1
    if action in ("ready", "claim", "heartbeat", "result"):
        worker.seen = now
    worker.save()
    key = request.headers.get("Idempotency-Key", "")[:128]
    if action == "offline":
        worker.seen = None
        worker.save(update_fields=["seen"])
        return reply(200)
    if action == "status":
        jobs.expire()
        return JsonResponse(dict(device=worker.name, seen=worker.seen, kind=worker.kind, roles=worker.roles,
                                 current=Job.objects.filter(worker=worker, state="运行").values_list("pk", flat=True).first(),
                                 queue=Job.objects.filter(target=worker.kind, state="排队").count()))
    if action in ("ready", "estimate", "backups", "stream", "finish"):
        return backup(worker, action, data, key, pk) if worker.kind == "backup" else reply(403)
    if worker.kind not in jobs.TARGETS:
        return reply(403)
    if action == "claim":
        tools = data.get("tools")
        if not key or not isinstance(tools, list) or not all(t in jobs.TOOLS for t in tools):
            return reply(422)
        payload = jobs.claim(worker, tools, key)
        return JsonResponse(payload) if payload else reply(204)
    if not key or (action == "heartbeat") != ("progress" in data):
        return reply(422)
    job = Job.objects.select_for_update().get(pk=pk, worker=worker)
    return reply(jobs.complete(job, data, key))


@api_view(["GET", "POST"])
@authentication_classes([])
@permission_classes([])
@parser_classes([JSONParser])
def machine(request, action, pk=None):
    if not settings.LOCAL and not request.is_secure():
        return reply(403)
    try:
        response = dispatch(request, action, pk)
    except Worker.DoesNotExist:
        return reply(401)
    except (Job.DoesNotExist, Transfer.DoesNotExist):
        return reply(403)
    except (IntegrityError, ValueError, OverflowError, OSError):
        return reply(409)
    response["Cache-Control"] = "private, no-store"
    return response
