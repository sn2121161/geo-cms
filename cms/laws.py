import secrets
import difflib
import hashlib
import re
from datetime import date, timedelta

from django import forms
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import evidence
from .models import Article, Event, Law, LawCheck, LawLink, LawParagraph, LawVersion
from .publishing import categories

EVENTS = ("公布", "生效", "开始适用", "分阶段适用", "过渡期结束", "修订", "废止")
STATES = ("待核实", "已公布", "已生效", "分阶段适用", "已废止")
DECISIONS = ("已批准", "历史版本")
IMPACT = {"低": "复核引用", "中": "考虑增加时效提示", "高": "请管理员及审核员判断是否撤下或修订"}


def staff(user):
    if not user.is_superuser and not categories(user):
        raise PermissionDenied


def parse_events(raw):
    events = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        fields = [s.strip() for s in line.split("|")]
        if len(fields) != 4 or not all(fields) or fields[0] not in EVENTS:
            raise ValueError("事件需填写类型、日期、条款和依据，用 | 分隔")
        if fields[1] != "待核实":
            fields[1] = date.fromisoformat(fields[1]).isoformat()
        events.append(dict(zip(("kind", "date", "clause", "basis"), fields)))
    return sorted(events, key=lambda e: e["date"])


def match(query, version, candidate=True):
    q = evidence.fold(query)
    law = version.law
    parts = [law.number, law.title, version.summary]
    parts += [" ".join(e.values()) for e in version.events]
    if q and candidate:
        parts += version.text.splitlines()
    for i, part in enumerate(parts):
        line = evidence.fold(part)
        if q.isascii() and q.isalpha():
            found = re.search(r"(?<![a-z])"+re.escape(q)+r"(?![a-z])", line)
            offset = found.start() if found else -1
        else:
            offset = line.find(q)
        if offset != -1:
            rank = (0 if line == q else 2) if i == 0 else (1 if i == 1 else 3)
            return rank, part[max(0, offset-40):offset+120]
    return None


def public_laws():
    rows = []
    for law in Law.objects.filter(deleted_at=None).order_by("slug"):
        versions = []
        for v in law.versions.filter(decision__in=DECISIONS).order_by("-pk").prefetch_related("links__article"):
            data = {"id": str(v.pk), "summary": v.summary, "state": v.state, "form": v.form,
                    "verified": v.verified.isoformat(), "url": v.url, "relation": v.relation,
                    "events": [{k: e[k] for k in ("kind", "date", "clause", "basis")} for e in v.events],
                    "articles": [link.article.slug for link in v.links.all() if link.article.simulated_live_id
                                 or (link.article.slug in ("demo-1", "demo-2", "demo-3") and law.slug.startswith("demo-"))],
                    "topics": v.topic_ids, "paragraphs": v.text.splitlines() if v.share_text else []}
            versions.append(data)
        if versions and law.versions.filter(decision="已批准").exists():
            rows.append(dict(id=law.slug, title=law.title, number=law.number, issuer=law.issuer,
                             market=law.market, product=law.product, kind=law.kind, versions=versions))
    return {"schemaVersion": 1, "laws": rows}


class LawForm(forms.ModelForm):
    class Meta:
        model = Law
        fields = ["slug", "number", "title", "issuer", "market", "product", "kind", "source", "frequency"]
        labels = dict(slug="路径标识", number="法规编号", title="原文名称", issuer="来源机构", market="市场",
                      product="产品", kind="法规类型", source="官方 HTTPS 地址", frequency="来源检查")
        widgets = {"frequency": forms.Select(choices=[(k, k) for k in ["手动", *evidence.INTERVAL]])}

    def clean_source(self):
        url = self.cleaned_data["source"]
        try:
            evidence.validate_source(url)
        except ValueError:
            raise forms.ValidationError("请填写有效的 HTTPS 地址")
        return url

    def clean_slug(self):
        value = self.cleaned_data["slug"]
        if not re.fullmatch("[a-z][a-z0-9-]*", value):
            raise forms.ValidationError("请以小写字母开头，仅含小写字母、数字和连字符")
        return value

    def clean_frequency(self):
        value = self.cleaned_data["frequency"]
        if value not in ["手动", *evidence.INTERVAL]:
            raise forms.ValidationError("检查周期无效")
        return value


def read_upload(request):
    upload = request.FILES.get("file")
    if upload:
        evidence.guard_size(upload.size)
        return evidence.bounded(upload.chunks())
    return request.POST.get("text", "").encode()


def index(request):
    staff(request.user)
    form = LawForm(request.POST if request.method == "POST" else None)
    if request.method == "POST":
        if not request.user.is_superuser:
            raise PermissionDenied
        if form.is_valid():
            try:
                with transaction.atomic():
                    law = form.save(commit=False)
                    if law.frequency != "手动":
                        law.next_check = timezone.now()
                    law.save()
                    evidence.ingest(law, read_upload(request), law.source, transcript=request.POST.get("text", ""))
                return redirect("law", pk=law.pk)
            except (ValueError, IntegrityError):
                form.add_error(None, "无法收录，请检查编号、文件、文本及剩余容量")
    params = request.GET
    versions = LawVersion.objects.filter(law__deleted_at=None).select_related("law").order_by("-pk")
    for field in ("market", "product", "kind"):
        if params.get(field):
            versions = versions.filter(**{"law__"+field: params[field]})
    if params.get("state"):
        versions = versions.filter(state=params["state"])
    if params.get("pending"):
        versions = versions.filter(decision="待复核")
    hits = []
    query = evidence.fold(params.get("q", "")[:150])
    candidates = set()
    if query:
        lookup = Q(normalized__contains=query)
        if re.fullmatch(r"[a-z]+|[\u3400-\u9fff]{2}", query):
            lookup |= Q(terms__contains=f" {query} ")
        candidates = set(LawParagraph.objects.filter(lookup).values_list("version_id", flat=True))
    for v in versions.defer("text").iterator(chunk_size=50):
        if any(params.get(name) and not any(e["kind"] in kinds and e["date"] == params[name]
                                           for e in v.events)
               for name, kinds in [("published", ["公布"]), ("applies", ["开始适用", "分阶段适用"])]):
            continue
        result = match(query, v, v.pk in candidates)
        if result:
            hits.append((result[0], v, result[1]))
    used = evidence.usage()
    active = Law.objects.filter(deleted_at=None)
    filters = [(k, label, active.order_by(k).values_list(k, flat=True).distinct(), params.get(k))
               for k, label in [("market", "市场"), ("product", "产品"), ("kind", "法规类型")]]
    return render(request, "laws.html", dict(form=form, hits=sorted(hits, key=lambda h:h[0]),
                  filters=filters, states=STATES, used=used, cap=evidence.CAP, warning=used>=0.8*evidence.CAP,
                  trash=Law.objects.exclude(deleted_at=None), pending=active.filter(versions__decision="待复核").distinct().count()))


def detail(request, pk):
    staff(request.user)
    law = get_object_or_404(Law, pk=pk, deleted_at=None)
    versions = law.versions.order_by("-id")
    version = get_object_or_404(versions, pk=request.GET["v"]) if request.GET.get("v","").isdigit() else versions.first()
    previous = versions.filter(pk__lt=version.pk).first()
    changes = list(difflib.unified_diff(previous.text.splitlines()[:3000], version.text.splitlines()[:3000],
                   fromfile="上一版本", tofile="当前版本", lineterm="")) if previous else []
    links = version.links.filter(article__category__in=categories(request.user)).select_related("article")
    return render(request, "law.html", dict(key=secrets.token_hex(16), law=law, v=version, versions=versions, links=links,
                  checks=law.checks.order_by("-pk")[:20], changes="\n".join(changes), states=STATES,
                  suggestion=IMPACT[version.impact], types=EVENTS, articles=Article.objects.order_by("slug")
                  if request.user.is_superuser else [], prior=versions.filter(decision="已批准").first()))


def review(user, law, v, data):
    if v.decision != "待复核" or law.versions.order_by("-pk").first().pk != v.pk:
        raise ValueError("版本已改变或已处理，请刷新")
    v.note = data.get("note", "").strip()
    v.reviewer = user
    if data["action"] == "退回":
        if not v.note:
            raise ValueError("请填写退回原因")
        v.decision = "已退回"
        v.save()
        return
    v.events = parse_events(data.get("events", ""))
    v.summary = data.get("summary", "").strip()
    v.relation = data.get("relation", "").strip()
    v.form = data.get("form")
    v.state = data.get("state")
    v.topic_ids = [x.strip() for x in data.get("topics", "").split(",") if x.strip()]
    if (not v.summary or not v.events or v.state not in STATES or v.form not in ("正式文本", "整合文本")
            or len(v.relation)>200 or any(not re.fullmatch("[a-z0-9-]+", x) for x in v.topic_ids)):
        raise ValueError("请核对摘要、条款事件、效力和专题标识")
    if not data.get("confirm"):
        raise ValueError("请确认公开范围")
    v.share_text = data.get("rights") == "yes"
    v.verified = timezone.localdate()
    v.decision = "已批准"
    law.versions.filter(decision="已批准").update(decision="历史版本")
    law.versions.filter(decision="待复核", pk__lt=v.pk).update(decision="已替代")
    v.save()


@require_POST
def action(request, pk):
    staff(request.user)
    data = request.POST
    op = data.get("action", "")
    if not request.user.is_superuser:
        raise PermissionDenied
    try:
        with transaction.atomic():
            evidence.lock_quota()
            law = get_object_or_404(Law.objects.select_for_update(), pk=pk)
            if op == "恢复" and law.deleted_at and law.deleted_at > timezone.now()-timedelta(days=30):
                law.deleted_at = law.deleted_by = None
                law.save()
            elif law.deleted_at:
                raise ValueError("已删除或已过期")
            elif op == "回收":
                law.deleted_at = timezone.now()
                law.deleted_by = request.user
                law.save()
            elif op == "导入":
                impact = data.get("impact", "中")
                if impact not in IMPACT:
                    raise ValueError("影响级别无效")
                evidence.ingest(law, read_upload(request), law.source, transcript=data.get("text",""), impact=impact)
            else:
                v = get_object_or_404(law.versions, pk=int(data.get("version", "0")))
                if op in ("批准", "退回"):
                    review(request.user, law, v, data)
                elif op == "关联" and data.get("clause","").strip() and v.decision=="待复核":
                    article = get_object_or_404(Article, pk=int(data.get("article","0")))
                    LawLink.objects.get_or_create(version=v, article=article, clause=data["clause"].strip()[:120])
                elif op == "下线":
                    if v.decision not in ("历史版本","已退回","已替代") or v.evidence.lawversion_set.exclude(
                            decision__in=["历史版本","已退回","已替代"]).exists():
                        raise ValueError("仍有当前版本使用该原件")
                    evidence.offline(v.evidence)
                elif op == "重新核对" and v.decision == "已退回" and law.versions.last()==v:
                    v.decision = "待复核"
                    v.save()
                else:
                    raise ValueError("操作不可用，请核对当前版本")
            Event.objects.create(actor=request.user.pk, action=f"法规 {pk} {op}")
    except (ValueError, IntegrityError) as exc:
        return render(request, "studio.html", {"error": str(exc) if isinstance(exc, ValueError)
                      and not isinstance(exc, UnicodeError) else "文件或记录无效"}, status=409)
    return redirect("/laws/" if op=="回收" else f"/laws/{pk}/")


@require_POST
def check(request, pk):
    staff(request.user)
    law = get_object_or_404(Law, pk=pk, deleted_at=None)
    key = request.headers.get("Idempotency-Key") or request.POST.get("key")
    if not key:
        return JsonResponse({"error":"缺少请求标识"}, status=400)
    token = hashlib.sha256(f"{request.user.pk}:{pk}:{key}".encode()).hexdigest()
    record = LawCheck.objects.filter(task_key=token).first()
    if not record:
        try:
            record = evidence.check(law, token)
        except IntegrityError:
            record = LawCheck.objects.get(task_key=token)
    if request.path.startswith("/api/"):
        return JsonResponse({"id":record.pk, "result":record.result})
    return redirect("law", pk=pk)


@transaction.atomic
def download(request, pk):
    staff(request.user)
    evidence.lock_quota()
    version = get_object_or_404(LawVersion, pk=pk, law__deleted_at=None, evidence__online=True)
    blob = version.evidence
    blob.accessed = timezone.now()
    blob.save(update_fields=["accessed"])
    response = HttpResponse(bytes(blob.payload), content_type="application/octet-stream")
    response["Content-Disposition"] = f'attachment; filename="{blob.pk}.bin"'
    return response
