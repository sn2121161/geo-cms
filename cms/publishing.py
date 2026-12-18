"""Revision-bound decisions and an offline publication queue."""
from datetime import timedelta

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from .contract import CATEGORIES, references, render, sha, validate
from .notices import notify
from .models import Article, Asset, Decision, Event, Item, Release

CLOSED = ("已取消", "已失效", "演练完成")


def categories(user, review=False):
    if not user.is_active:
        return set()
    if user.is_superuser:
        return set(CATEGORIES)
    roles = ["审核员"] if review else ["审核员", "编辑"]
    if not user.groups.filter(name__in=roles).exists():
        return set()
    return set(user.grant_set.values_list("category", flat=True)) & set(CATEGORIES)


def authorize(user, category, review=False):
    if category not in categories(user, review):
        raise PermissionDenied


def snapshot(article):
    if article.latest_revision.content["data"] != article.data:
        raise ValueError("当前数据与修订不一致")
    return sha([article.slug, article.category, article.data])


@transaction.atomic
def decide(user, pk, version, action, note=""):
    article = Article.objects.select_for_update().get(pk=pk)
    authorize(user, article.category, action != "提交")
    if article.latest_revision_id != version:
        raise ValueError("修订已改变，请重新核对")
    if action == "提交" and article.status in ("草稿", "已退回", "历史已审"):
        validate(article.data)
        article.status = "待审"
    elif action in ("通过", "退回") and article.status == "待审":
        if action == "退回" and not note.strip():
            raise ValueError("请填写退回原因")
        article.status = "已批准" if action == "通过" else "已退回"
    else:
        raise ValueError("操作与当前状态不符")
    decision = Decision.objects.create(actor=user, revision=article.latest_revision,
                            digest=snapshot(article), result=action, note=note)
    article.save(update_fields=["status"])
    Event.objects.create(actor=user.pk, action=f"{action}修订 {version}")
    kind = "文章待审" if action == "提交" else "审核结果"
    notify(f"decision:{decision.pk}", kind, f"稿件 #{article.pk} · 修订 {version} · {article.status}",
           f"/article/{article.pk}/", article.category,
           owner=None if action == "提交" else article.latest_revision.user)


def manifest(article, decision):
    if (article.status != "已批准" or decision.result != "通过"
            or article.latest_revision_id != decision.revision_id
            or snapshot(article) != decision.digest):
        raise ValueError("审批失效，请核对新版本")
    data = article.data
    validate(data)
    meta = dict(data["meta"], reviewStatus="reviewed", draft=False,
                reviewedDate=timezone.localdate(decision.created).isoformat())
    images, links = references(data)
    assets = {}
    for path in sorted(images):
        asset = Asset.objects.filter(category=article.category, path=path).first()
        if not asset:
            raise ValueError("图片缺失或未授权")
        with asset.image.open() as f:
            if sha(f.read()) != asset.digest:
                raise ValueError("图片已变化")
        assets["public" + path] = asset.digest
    return {"file": f"src/content/articles/{article.slug}.md",
            "markdown": render({"meta": meta, "body": data["body"]}),
            "assets": assets, "links": sorted(links), "baseline": article.baseline}


def check_links(items):
    visible = {a.url for a in Article.objects.exclude(simulated_live=None)}
    visible.update(item.article.url for item in items)
    visible.update(["/", "/about/"] + [f"/{name}/" for name in CATEGORIES])
    for item in items:
        for link in item.manifest["links"]:
            if link not in visible:
                raise ValueError("未发布或未知站内链接，请改为纯文本并重新审核")


@transaction.atomic
def plan(user, versions, due=None):
    if not versions:
        raise ValueError("请选择已批准的文章")
    articles = list(Article.objects.select_for_update().filter(pk__in=versions).order_by("pk"))
    if len(articles) != len(versions):
        raise ValueError("文章不存在")
    key = sha([user.pk, sorted(versions.items()), due.isoformat() if due else None])
    for article in articles:
        authorize(user, article.category, True)
    previous = Release.objects.filter(key=key).first()
    if previous and previous.state not in ("已取消", "已失效"):
        return previous
    if previous:
        previous.key = sha(["closed", previous.pk, previous.key])
        previous.save(update_fields=["key"])
    if due and due <= timezone.now():
        raise ValueError("预约必须晚于当前时间")
    batch = Release.objects.create(key=key, actor=user, due=due or timezone.now(), scheduled=bool(due))
    items = []
    for article in articles:
        version = versions[article.pk]
        if article.latest_revision_id != version:
            raise ValueError("所选版本已改变")
        if Item.objects.filter(decision__revision_id=version).exclude(
                batch__state__in=["已取消", "已失效"]).exists():
            raise ValueError("该版本已加入批次")
        decision = Decision.objects.filter(revision_id=version, result="通过").last()
        if not decision:
            raise ValueError("尚未批准")
        items.append(Item.objects.create(batch=batch, article=article, decision=decision,
                                         manifest=manifest(article, decision)))
    check_links(items)
    Event.objects.create(actor=user.pk, action=f"确认演练批次 {batch.pk}")
    return batch


def recheck(batch):
    items = list(batch.items.select_related("decision").order_by("article_id"))
    for item in items:
        article = Article.objects.select_for_update().get(pk=item.article_id)
        authorize(batch.actor, article.category, True)
        if manifest(article, item.decision) != item.manifest:
            raise ValueError("清单变化")
    check_links(items)
    return sha([i.manifest for i in items])


def failure(batch, message, temporary=False):
    batch.error = message
    batch.retry_at = None
    if temporary and batch.attempt < 3:
        batch.retry_at = timezone.now() + timedelta(minutes=(1, 5, 15)[batch.attempt])
        batch.attempt += 1
    batch.state = "部署失败" if batch.merged else "检查失败"
    event = Event.objects.create(actor=batch.actor_id, action=f"批次 {batch.pk} {batch.state}")
    notify(f"release:{event.pk}", "发布异常", f"批次 #{batch.pk} · {batch.state}", f"/#batch-{batch.pk}")
    batch.save()


@transaction.atomic
def advance(pk, action="tick", user=None, expected="", due=None):
    batch = Release.objects.select_for_update().get(pk=pk)
    now = timezone.now()
    if user:
        for item in batch.items.select_related("article"):
            authorize(user, item.article.category, True)
    if action != "tick" and user is None:
        raise PermissionDenied
    if batch.state in CLOSED:
        return batch
    if action == "取消" and not batch.merged:
        batch.retry_at = None
        batch.state = "已取消"
    elif action == "改期" and batch.state == "已预约" and due and due > now:
        batch.due = due
        batch.scheduled = True
    elif action == "tick" and (batch.due > now or (
            batch.state != "已预约" and not (batch.retry_at and batch.retry_at <= now))):
        return batch
    elif action == "tick" and batch.state == "已预约" and batch.scheduled and now - batch.due > timedelta(minutes=5):
        batch.state = "待重新确认"
    elif action == "模拟中断" and batch.state == "待回执":
        failure(batch, "隔离演练中断", True)
        return batch
    elif action == "回执" and batch.state == "待回执" and expected == batch.merged:
        return receipt(pk, expected, f"local-{pk}")
    elif action in ("tick", "重试", "确认合并"):
        if action == "重试" and batch.state not in ("检查失败", "部署失败", "待重新确认"):
            raise ValueError("当前不可重试")
        if action == "确认合并" and (batch.state != "待合并" or expected != batch.head):
            raise ValueError("PR 版本不匹配")
        batch.retry_at = None
        batch.error = ""
        try:
            head = recheck(batch)
            if batch.head and batch.head != head:
                raise ValueError("批次摘要不匹配")
        except (PermissionDenied, ValueError, FileNotFoundError):
            batch.state = "已失效"
            batch.error = "权限、审批或素材变化，请重新核对"
        except OSError:
            failure(batch, "读取素材暂时失败", True)
            return batch
        else:
            batch.head = head
            batch.state = "待合并"
            if batch.scheduled or action == "确认合并" or batch.merged:
                batch.merged = sha([pk, head])
                batch.state = "待回执"
    else:
        raise ValueError("批次状态或时间不符")
    batch.save()
    event = Event.objects.create(actor=user.pk if user else batch.actor_id, action=f"批次 {pk} {batch.state}")
    if batch.state in ("已失效", "待重新确认"):
        notify(f"release:{event.pk}", "发布异常", f"批次 #{pk} · {batch.state}", f"/#batch-{pk}")
    return batch


@transaction.atomic
def receipt(pk, merged, run):
    batch = Release.objects.select_for_update().get(pk=pk)
    if batch.state == "演练完成" and batch.receipt == run and merged == batch.merged:
        return batch
    if not merged or batch.merged != merged or batch.state != "待回执":
        raise ValueError("不匹配的回执")
    for item in batch.items.order_by("article_id"):
        article = Article.objects.select_for_update().get(pk=item.article_id)
        if (article.simulated_live_id or 0) >= item.decision.revision_id:
            raise ValueError("已有更新回执，禁止回退")
        article.simulated_live_id = item.decision.revision_id
        article.save(update_fields=["simulated_live"])
    batch.state = "演练完成"
    batch.receipt = run
    batch.save()
    Event.objects.create(actor=batch.actor_id, action=f"批次 {pk} 演练完成")
    return batch


def tick():
    now = timezone.now()
    from django.db.models import Q
    pending = Release.objects.filter(Q(state="已预约", due__lte=now) |
                                     Q(state__in=["检查失败", "部署失败"], retry_at__lte=now))
    for pk in list(pending.order_by("due").values_list("pk", flat=True)[:50]):
        advance(pk)
