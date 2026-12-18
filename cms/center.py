import secrets
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from . import jobs, machines, transfers
from .models import Article, Event, Role, Topic, Transfer, Worker, Workflow


@transaction.atomic
def change(user, d):
    action = d["action"]
    if action == "指派":
        topic = get_object_or_404(Topic, pk=int(d["topic"])) if d.get("topic") else None
        article = get_object_or_404(Article, pk=int(d["article"]))
        if str(article.latest_revision_id) != d["version"]:
            raise ValueError("稿件已更新，请刷新")
        flow = jobs.launch(user, article, topic, d.get("target"), d.get("specialist"))
        return redirect(f"/ai/{flow.pk}/")
    if action == "创建":
        kind, roles = d["kind"], d.getlist("roles")
        if kind not in (*jobs.TARGETS, "backup") or not d["name"].strip() or len(d["name"]) > 60:
            raise ValueError("请检查设备名称和类型")
        if kind != "backup" and (not roles or any(r not in jobs.PROMPTS for r in roles)):
            raise ValueError("请勾选授权角色")
        worker = Worker(name=d["name"].strip(), kind=kind, roles=[] if kind == "backup" else roles)
        code = machines.issue(worker)
    elif action in ("轮换", "停用", "确认备份"):
        worker = get_object_or_404(Worker.objects.select_for_update(), pk=int(d["worker"]))
        if action == "确认备份":
            transfers.request_copy(worker, "后台", d["key"], int(d["estimate"]))
        elif action == "停用":
            machines.disable(worker)
        else:
            code = machines.issue(worker)
    elif action == "保存角色":
        role = get_object_or_404(Role.objects.select_for_update(), name=d["role"])
        if (role.version != int(d["version"]) or d["tool"] not in jobs.TOOLS or d["target"] not in jobs.TARGETS
                or not 0 <= int(d["cents"]) <= 100000 or not 10 <= int(d["seconds"]) <= 1800
                or not 0 < len(d["prompt"].strip()) <= 1000 or not 0 < len(d["model"].strip()) <= 80):
            raise ValueError("角色版本或参数无效")
        role.version += 1
        role.tool, role.model, role.target = d["tool"], d["model"], d["target"]
        role.prompt, role.seconds, role.cents = d["prompt"], int(d["seconds"]), int(d["cents"])
        role.save()
        Event.objects.create(actor=user.pk, action=f"更新角色 {role.name} v{role.version}")
        return redirect("/ai/")
    else:
        raise ValueError("未知操作")
    Event.objects.create(actor=user.pk, action=f"{action}设备 {worker.pk}")
    if action in ("创建", "轮换"):
        return code
    return redirect("/ai/")


@require_http_methods(["GET", "POST"])
def center(request, pk=None):
    if not request.user.is_superuser:
        return HttpResponseForbidden()
    jobs.expire()
    transfers.expire()
    error = code = ""
    if request.method == "POST":
        try:
            d = request.POST
            if pk:
                jobs.advance(request.user, pk, d["action"], int(d["last"]))
                return redirect(request.path)
            result = change(request.user, d)
            if not isinstance(result, str):
                return result
            code = result
        except (KeyError, IntegrityError, OSError, OverflowError):
            error = "操作未完成，请检查设备名称、媒体和请求参数"
        except ValueError as exc:
            error = str(exc) if str(exc)[:1] and str(exc)[0] > "z" else "请检查输入"
    if pk:
        flow = get_object_or_404(Workflow, pk=pk)
        items = list(flow.jobs.order_by("pk"))
        for item in items:
            if item.started:
                item.elapsed = int(((item.ended or timezone.now()) - item.started).total_seconds())
        return render(request, "workflow.html", dict(flow=flow, items=items, last=items[-1],
                      editable="编辑" in jobs.answers(flow), stale=jobs.stale(flow), error=error))
    workers = list(Worker.objects.all().order_by("pk"))
    estimate = None
    for w in workers:
        w.online = w.seen and w.seen > timezone.now() - timedelta(seconds=45)
        if w.kind == "backup" and w.online:
            try:
                estimate = transfers.estimate()
            except (OSError, ValueError):
                error = "估算失败，请检查媒体"
    return render(request, "center.html", dict(
        error=error, code=code, workers=workers, roles=jobs.roles(), tools=jobs.TOOLS,
        flows=Workflow.objects.select_related("article", "topic").order_by("-pk")[:100],
        articles=Article.objects.filter(status__in=jobs.EDITABLE, latest_revision__isnull=False),
        topics=Topic.objects.all(), estimate=estimate, key=secrets.token_hex(16),
        copies=Transfer.objects.select_related("worker").order_by("-pk")[:10]))
