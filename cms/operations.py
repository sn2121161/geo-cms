from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.http import HttpResponseForbidden, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from . import metrics, notices
from .models import Article, ChannelRule, Delivery, Event, MetricDaily, Notice


@require_http_methods(["GET", "POST"])
def inbox(request):
    items = Notice.objects.filter(recipient=request.user).order_by("-pk")
    if request.method == "POST":
        item = get_object_or_404(items, pk=request.POST.get("id"))
        if not notices.allowed(request.user, item.kind, item.category):
            return HttpResponseForbidden()
        item.seen = True
        item.save(update_fields=["seen"])
        return redirect(item.path)
    visible = [n for n in items[:100] if notices.allowed(request.user, n.kind, n.category)]
    return render(request, "inbox.html", {"items": visible})


@transaction.atomic
def update(request, sample):
    data = request.POST
    if data.get("action") == "channels" and not sample:
        for kind in notices.KINDS:
            ChannelRule.objects.update_or_create(kind=kind, defaults={
                channel: kind in data.getlist(channel) for channel in notices.CHANNELS})
        Event.objects.create(actor=request.user.pk, action="更新通知渠道")
    elif data.get("action") == "retry":
        row = get_object_or_404(Delivery.objects.select_for_update(), pk=data.get("id"), notice__sample=sample)
        if row.state not in ("失败", "待核对") or str(row.attempts) != data.get("attempt"):
            return HttpResponse("状态已变化，请刷新", status=409)
        row.state, row.error, row.updated = "待投递", "", timezone.now()
        row.save()
        Event.objects.create(actor=request.user.pk, action=f"重新排队通知 {row.pk}")
        if sample:
            notices.deliver(row.pk)
    else:
        return HttpResponse(status=400)
    return redirect("/operations/?demo=1" if sample else "/operations/")


def panels(rows, today):
    for source, label in metrics.SOURCES.items():
        history = [r for r in rows if r.source == source]
        latest = history[0] if history else None
        valid = next((r for r in history if r.succeeded), None)
        status = latest.status if latest else "未接入"
        if latest and status == "正常":
            age = timezone.now() - latest.collected
            if age > timedelta(minutes=15 if source == "host" else 2160):
                status = "采集已过期"
            elif latest.day < today-timedelta(days=1):
                status = "数据延迟"
        values = valid.values if valid else {}
        popular = values.get("popular", [])
        articles = Article.objects.in_bulk([pk for pk, count in popular])
        yield dict(source=source, title=label, status=status, latest=latest, valid=valid,
                   collected=max((r.collected for r in history), default=None),
                   fields=[(title, values.get(k)) for k, title in metrics.FIELDS[source].items()],
                   popular=[(articles[pk], count) for pk, count in popular if pk in articles])


@require_http_methods(["GET", "POST"])
def dashboard(request):
    if not request.user.is_superuser:
        return HttpResponseForbidden()
    sample = settings.LOCAL and request.GET.get("demo") == "1"
    if request.method == "POST":
        return update(request, sample)
    days = 7 if request.GET.get("days") == "7" else 30
    today = timezone.localdate()
    report = metrics.report(days, sample)
    if request.GET.get("format") == "json":
        res = JsonResponse(report)
        res["Content-Disposition"] = 'attachment; filename="capacity.json"'
        return res
    rows = list(MetricDaily.objects.filter(sample=sample, day__range=(report["start"], today)).order_by("-day"))
    ga = {row.day: row for row in rows if row.source == "ga4" and row.succeeded}
    maximum = max([1] + [r.values["views"] for r in ga.values()])
    trend = []
    for i in reversed(range(days)):
        day = today-timedelta(days=i)
        row = ga.get(day)
        value = row.values["views"] if row else None
        trend.append((day, value, round(value*100/maximum) if row else None))
    rules = ChannelRule.objects.in_bulk()
    return render(request, "operations.html", dict(
        sample=sample, local=settings.LOCAL, days=days, report=report, trend=trend,
        panels=list(panels(rows, today)), rules=[(k, rules.get(k)) for k in notices.KINDS],
        deliveries=Delivery.objects.filter(notice__sample=sample).select_related("notice").order_by("-updated")[:60]))
