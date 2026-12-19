import difflib
import io
import json
import re
from datetime import date, datetime
from functools import wraps

from django import forms
from django.core.exceptions import PermissionDenied
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef
from django.http import FileResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST
from PIL import Image

from .contract import CATEGORIES, MD, SLUG, preview, sha
from .models import Item, LawVersion, Article, Asset, Decision, Release, Topic
from .publishing import advance, authorize, categories, decide, plan


class Editor(forms.Form):
    title = forms.CharField(label="文章标题", max_length=200)
    slug = forms.RegexField(regex="^" + SLUG + "$", label="永久路径 ID", max_length=200)
    category = forms.ChoiceField(label="栏目")
    productType = forms.CharField(label="产品类型", required=False)
    pubDate = forms.DateField(label="刊发日期", initial=timezone.localdate, widget=forms.DateInput(attrs={"type": "date"}))
    updatedDate = forms.DateField(label="修订日期", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    verifiedDate = forms.DateField(label="来源核对日", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    markets = forms.CharField(label="市场（逗号分隔，首页筛选支持欧盟、东南亚、中东、拉美）", required=False)
    tags = forms.CharField(label="标签（逗号分隔）", required=False)
    topics = forms.CharField(label="专题（逗号分隔）", required=False)
    description = forms.CharField(label="摘要", required=False)
    tldr = forms.CharField(label="核心结论", required=False, widget=forms.Textarea(attrs={"rows": 3}))
    heroImage = forms.CharField(label="题图路径", required=False)
    body = forms.CharField(label="正文", strip=False, required=False, widget=forms.Textarea(attrs={"rows": 24}))
    sources = forms.CharField(label="来源 · 每行 名称 | URL", required=False, widget=forms.Textarea(attrs={"rows": 3}))
    faqs = forms.CharField(label="常见问题 · 每行 问题 | 回答", required=False, widget=forms.Textarea(attrs={"rows": 3}))
    facts = forms.CharField(label="内部事实卡 · 每行 主张 | 证据位置 | 原文 | 核实人 | 日期", required=False,
                            widget=forms.Textarea(attrs={"rows": 3}))
    summary = forms.CharField(label="本次公开修订摘要", required=False)
    version = forms.IntegerField(widget=forms.HiddenInput, initial=0)

    def __init__(self, user, article, *args, **kwargs):
        initial = {}
        if article:
            d = article.data
            m = d["meta"]
            initial = dict(m, slug=article.slug, category=article.category, version=article.latest_revision_id,
                           body=d["body"], topics="，".join(d.get("topics", [])),
                           facts="\n".join(" | ".join(row) for row in d.get("facts", [])))
            for k in ["markets", "tags"]:
                initial[k] = "，".join(m.get(k, []))
            for k, a, b in [("sources", "name", "url"), ("faqs", "q", "a")]:
                initial[k] = "\n".join(row[a] + " | " + row[b] for row in m.get(k, []))
        super().__init__(*args, initial=initial, **kwargs)
        self.fields["category"].choices = [(k, v) for k, v in CATEGORIES.items() if k in categories(user)]
        if article:
            for k in ["category", "slug"]:
                self.fields[k].disabled = True

    def payload(self, article):
        c = self.cleaned_data
        meta = {}
        for k in ("title", "description", "tldr", "heroImage", "productType", "pubDate", "verifiedDate", "updatedDate"):
            if c[k]:
                meta[k] = str(c[k])
        meta["category"] = CATEGORIES[c["category"]]
        for k in ("markets", "tags", "topics"):
            meta[k] = list(dict.fromkeys(t.strip() for t in re.split("[,，]", c[k]) if t.strip()))
        if any(len(t) > 100 for t in meta["topics"]):
            raise ValueError("专题过长")
        for k, a, b in [("sources", "name", "url"), ("faqs", "q", "a")]:
            meta[k] = []
            for line in c[k].splitlines():
                if line.strip():
                    left, sep, right = line.partition("|")
                    if not sep:
                        raise ValueError("请用 | 分隔来源与问答")
                    meta[k].append({a: left.strip(), b: right.strip()})
        facts = []
        for line in c["facts"].splitlines():
            if line.strip():
                row = [s.strip() for s in line.split("|")]
                if len(row) != 5 or not all(row):
                    raise ValueError("每张事实卡需填写五项")
                date.fromisoformat(row[-1])
                facts.append(row)
        meta["revisions"] = list(article.data["meta"].get("revisions", [])) if article else []
        if c["summary"]:
            meta["revisions"].append({"date": str(timezone.localdate()), "summary": c["summary"]})
        return {"topics": meta.pop("topics"), "facts": facts, "meta": meta,
                "body": c["body"].replace("\r\n", "\n")}


def guarded(view):
    @wraps(view)
    def inner(request, *args, **kwargs):
        try:
            with transaction.atomic():
                return view(request, *args, **kwargs)
        except (ValueError, IntegrityError, Article.DoesNotExist, Release.DoesNotExist) as exc:
            message = str(exc) if isinstance(exc, ValueError) else "记录已存在或已变化"
            return render(request, "studio.html", {"error": message}, status=409)
    return inner


def accessible(user):
    return Article.objects.filter(category__in=categories(user))


def desk(request):
    assigned = Item.objects.filter(decision__revision_id=OuterRef("latest_revision_id")).exclude(
        batch__state__in=["已取消", "已失效"])
    articles = accessible(request.user).annotate(in_batch=Exists(assigned)).order_by("-latest_revision_id")
    topic = request.GET.get("topic")
    state = request.GET.get("state")
    if topic:
        articles = articles.filter(topics__name=topic)
    if state:
        articles = articles.filter(status=state)
    allowed = categories(request.user, True)
    batches = Release.objects.exclude(items__article__category__in=set(CATEGORIES)-allowed).order_by("-pk")
    return render(request, "studio.html", {
        "articles": articles, "allowed": allowed, "topic": topic, "state": state,
        "topics": Topic.objects.filter(article__in=accessible(request.user)).distinct(),
        "batches": batches.prefetch_related("items__article", "items__decision"),
        "laws_pending": LawVersion.objects.filter(law__deleted_at=None, decision="待复核").count(),
        "pending": accessible(request.user).filter(status="待审").count(),
        "failed": batches.filter(state__in=["检查失败", "部署失败", "已失效", "待重新确认"]).count(),
        "today": batches.filter(due__date=timezone.localdate(), state="已预约").count(),
    })


def difference(old, new):
    def lines(d):
        return (json.dumps({k: v for k, v in d.items() if k != "body"}, ensure_ascii=False, indent=2)
                + "\n" + d.get("body", "")).splitlines()
    return "\n".join(difflib.unified_diff(lines(old), lines(new), "原版本", "当前版本", lineterm=""))


@guarded
def edit(request, pk=None):
    article = get_object_or_404(accessible(request.user).select_for_update(), pk=pk) if pk else None
    form = Editor(request.user, article, request.POST if request.method == "POST" else None)
    context = {"form": form, "article": article, "allowed": categories(request.user, True),
               "assets": Asset.objects.filter(category__in=categories(request.user))}
    code = 200
    if article:
        context["history"] = article.revisions.order_by("-id")
        context["notes"] = Decision.objects.filter(revision__in=article.revisions.all()).order_by("-id")
        if request.GET.get("revision"):
            rev = get_object_or_404(article.revisions, pk=request.GET["revision"])
            context["diff"] = difference(rev.content["data"], article.data)
    if form.is_valid():
        c = form.cleaned_data
        data = form.payload(article)
        authorize(request.user, c["category"])
        context["diff"] = difference(article.data if article else {}, data)
        if c["version"] != (article.latest_revision_id if article else 0):
            context["conflict"] = "已出现新版，请保留本页修改并另开页面核对差异。"
            code = 409
        elif request.POST.get("intent") == "save":
            if not article:
                article = Article(slug=c["slug"], category=c["category"])
            article.data = data
            article.status = "草稿"
            article.save()
            article.topics.set([Topic.objects.get_or_create(name=t)[0] for t in data["topics"]])
            article.save_revision(user=request.user)
            return redirect("edit", pk=article.pk)
        else:
            context["check"] = True
    return render(request, "edit.html", context, status=code)


@require_POST
@guarded
def decision(request, pk):
    decide(request.user, pk, int(request.POST.get("version", "0")), request.POST.get("action"),
           request.POST.get("note", "").strip())
    return redirect("edit", pk=pk)


def due_time(value):
    if not value:
        return None
    return timezone.make_aware(datetime.strptime(value, "%Y-%m-%dT%H:%M"))


@require_POST
@guarded
def schedule(request):
    versions = dict(tuple(map(int, v.split(":"))) for v in request.POST.getlist("selected"))
    due = due_time(request.POST.get("due"))
    if not request.POST.get("confirm"):
        raise ValueError("请确认版本与时间")
    batch = plan(request.user, versions, due)
    if not due:
        advance(batch.pk)
    return redirect("/#releases")


@require_POST
@guarded
def update(request, pk):
    action = request.POST.get("action")
    if action not in {"取消", "改期", "重试", "确认合并", "模拟中断", "回执"}:
        raise ValueError("未知操作")
    advance(pk, action, request.user, request.POST.get("expected"), due_time(request.POST.get("due")))
    return redirect("/#releases")


@require_POST
def formatted(request):
    body = request.POST.get("body", "")
    blocks = []
    for t in MD.parse(body):
        if t.level == 0 and t.map:
            blocks.append([*t.map, t.type])
    return JsonResponse({"html": preview(body), "blocks": blocks})


@require_POST
@guarded
def upload(request):
    category = request.POST.get("category")
    authorize(request.user, category)
    f = request.FILES.get("file")
    alt, rights = (request.POST.get(k, "").strip() for k in ("alt", "rights"))
    if not f or f.size > 8*1024*1024 or not alt or not rights or max(len(alt), len(rights)) > 200:
        raise ValueError("请选择 8 MiB 以内的 PNG，填写替代文字及权利来源")
    from .evidence import guard_size
    guard_size(f.size)
    try:
        image = Image.open(f, formats=["PNG"])
        if image.width * image.height > 16000000 or image.is_animated:
            raise ValueError("仅接受 1600 万像素以内的静态 PNG")
        buf = io.BytesIO()
        image.convert("RGBA").save(buf, format="WEBP", quality=88)
    except (OSError, Image.DecompressionBombError):
        raise ValueError("无法读取 PNG")
    binary = buf.getvalue()
    name = category + "-" + sha(binary) + ".webp"
    asset, new = Asset.objects.get_or_create(path="/images/" + name, defaults={
        "digest": sha(binary), "category": category, "alt": alt, "rights": rights})
    if new:
        asset.image.save(name, ContentFile(binary))
        f.seek(0)
        asset.original.save(name[:-5] + ".png", f)
    return JsonResponse({"path": asset.path, "alt": asset.alt})


def image(request, name):
    asset = get_object_or_404(Asset, path="/images/" + name)
    authorize(request.user, asset.category)
    return FileResponse(asset.image.open(), content_type="image/webp")


@guarded
def calendar(request):
    import calendar as calendar_lib
    from datetime import timedelta

    today = timezone.localdate()
    current = date.fromisoformat(request.GET.get("month", today.strftime("%Y-%m")) + "-01")
    dates = list(calendar_lib.Calendar().itermonthdates(current.year, current.month))
    allowed = categories(request.user, True)
    batches = Release.objects.exclude(items__article__category__in=set(CATEGORIES)-allowed)
    batches = batches.filter(due__date__range=(dates[0], dates[-1]))
    topics = Topic.objects.filter(article__in=accessible(request.user))
    if topic := request.GET.get("topic"):
        batches = batches.filter(items__article__topics__name=topic)
        topics = topics.filter(name=topic)
    if status := request.GET.get("status"):
        batches = batches.filter(state=status)
    market = request.GET.get("market")
    events = {}
    for batch in batches.distinct().order_by("due").prefetch_related("items__decision", "items__article"):
        if market and not any(market in i.decision.revision.content["data"]["meta"]["markets"]
                              for i in batch.items.all()):
            continue
        events.setdefault(timezone.localdate(batch.due), []).append(batch)
    follow = {}
    for topic in topics.distinct():
        follow.setdefault(topic.follow_up, []).append(topic)
    return render(request, "calendar.html", {
        "days": [(d, events.get(d, []), follow.get(d, [])) for d in dates],
        "today": today, "current": current, "month": current.strftime("%Y-%m"),
        "prev": (current-timedelta(days=1)).strftime("%Y-%m"),
        "next": (current+timedelta(days=32)).strftime("%Y-%m"),
    })


@require_POST
@guarded
def follow_up(request, pk):
    if not request.user.is_superuser:
        raise PermissionDenied
    topic = get_object_or_404(Topic, pk=pk)
    value = request.POST.get("date")
    topic.follow_up = date.fromisoformat(value) if value else None
    topic.save()
    return redirect("/calendar/")
