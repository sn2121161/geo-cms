"""Site layout editor. No outgoing network or production write capability."""
import json
import re
from copy import deepcopy

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

from .models import Event, SiteState, SiteVersion

DOMAIN = "https://tools.oversea-observe.online/"
NAV = [("首页", "/"), ("案例分析", "/cases/"), ("法规解读", "/guides/"),
       ("风险清单", "/checklists/"), ("专题", "/topics/"), ("法规库", "/laws/"),
       ("在线工具", "/tools/"), ("关于", "/about/")]
KINDS = ["articles", "topics", "laws", "tools"]
FIELDS = {
    "nav": {"label", "href"},
    "home": {"kind", "limit", "pins"},
    "topics": {"id", "title", "description", "articles", "tools"},
    "tools": {"id", "title", "description", "icon", "category", "url", "articles"},
}


def defaults(sample=False):
    config = {
        "nav": [dict(label=k, href=v, visible=v != "/laws/") for k, v in NAV],
        "home": [dict(kind=k, limit=100 if k == "articles" else 4, pins=[], visible=k != "laws")
                 for k in KINDS],
        "topics": [], "tools": [],
    }
    if sample:
        config["home"][0]["limit"] = 3
        config["home"][0]["pins"] = ["demo-1"]
        config["home"] = [config["home"][i] for i in [1, 3, 0, 2]]
        config["topics"] = [
            dict(id="garden", title="园林设备出库准备", description="从包装标识到出库复核，逐项查看随货资料。",
                 articles=["demo-1", "demo-3"], tools=["check"], visible=True),
            dict(id="files", title="产品资料归档", description="整理说明书、版本号和留档记录。",
                 articles=["demo-2"], tools=["record"], visible=True),
        ]
        config["tools"] = [
            dict(id="check", title="出库核对表", category="发货准备", icon="勾",
                 description="勾选出库前的三项检查，查看完成进度。", url=DOMAIN+"check/",
                 articles=["demo-3"], visible=True),
            dict(id="record", title="版本编号生成器", category="资料管理", icon="册",
                 description="按日期和修订次数生成归档编号。", url=DOMAIN+"record/",
                 articles=["demo-2"], visible=True),
        ]
    return config


def require(condition, message):
    if not condition:
        raise ValueError(message)


def tool_url(url):
    return re.fullmatch(re.escape(DOMAIN) + r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*/?", url)


def snapshot(config):
    require(isinstance(config, dict) and set(config) == set(FIELDS), "配置结构无效")
    result = {"schemaVersion": 1}
    for group, fields in FIELDS.items():
        rows = config[group]
        require(type(rows) is list and len(rows) <= 100, "每组最多 100 项")
        seen = set()
        result[group] = []
        for row in rows:
            require(type(row) is dict and set(row) == fields | {"visible"} and
                    type(row["visible"]) is bool, "发现未知字段或缺少字段")
            for field in fields:
                value = row[field]
                if field in {"pins", "articles", "tools"}:
                    require(type(value) is list and len(value) <= 200 and
                            all(isinstance(x, str) and len(x) <= 200 and
                                re.fullmatch(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", x) for x in value)
                            and len(set(value)) == len(value), "关联 ID 应为不重复的路径标识")
                elif field == "limit":
                    require(type(value) is int and 1 <= value <= 100, "展示条数应为 1–100")
                else:
                    require(type(value) is str and value.strip() == value and 0 < len(value) <= 240
                            and not re.search(r"[<>\x00-\x1f]", value), f"请检查 {field} 字段")
            key = row.get("id", row.get("kind", row.get("href")))
            require(key not in seen, "同组内标识或链接重复")
            seen.add(key)
            if group == "nav":
                require(key in dict(NAV).values() or tool_url(key), "无效的导航地址")
            elif group == "home":
                require(key in KINDS, "未知首页模块")
            else:
                require(re.fullmatch("[a-z0-9][a-z0-9-]{0,63}", key), "标识请用小写英文、数字和连字符")
                if group == "tools":
                    require(tool_url(row["url"]), "工具需使用指定域名下的 HTTPS 深链")
            if row["visible"] and key not in ("laws", "/laws/"):
                result[group].append({k: deepcopy(row[k]) for k in sorted(fields)})
        if group == "home":
            require(seen == set(KINDS), "缺少首页模块")
    ids = {group: {x["id"] for x in result[group]} for group in ("tools", "topics")}
    for topic in result["topics"]:
        topic["tools"] = [k for k in topic["tools"] if k in ids["tools"]]
    for module in result["home"]:
        kind = module["kind"]
        if kind in ids:
            module["pins"] = [k for k in module["pins"] if k in ids[kind]]
    require(len({x["url"].rstrip("/") for x in config["tools"]}) == len(config["tools"]),
            "工具地址重复")
    hidden = {x["url"].rstrip("/") for x in config["tools"] if not x["visible"]}
    result["nav"] = [x for x in result["nav"] if x["href"].rstrip("/") not in hidden
                     and (x["href"] not in ("/tools/", "/topics/") or ids[x["href"].strip("/")])]
    require(any(m["kind"] == "articles" or ids[m["kind"]] for m in result["home"]), "请保留可显示的首页模块")
    return result


@require_http_methods(["GET", "POST"])
def site(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    state, _ = SiteState.objects.get_or_create(pk=1)
    if request.method == "GET":
        if settings.LOCAL and "status" in request.GET:
            try:
                status = json.loads((settings.BASE_DIR / ".local/site-status.json").read_text())
            except (OSError, ValueError):
                status = {"phase": "等待本机演练服务"}
            return JsonResponse(status)
        source = state.current
        if request.GET.get("version", "").isdigit():
            source = SiteVersion.objects.filter(pk=request.GET["version"]).first()
        return render(request, "site.html", {
            "local_demo": settings.LOCAL, "state": state, "initial": source.config if source else defaults(),
            "history": SiteVersion.objects.order_by("-id")[:15],
        })
    try:
        body = json.loads(request.body)
        require(isinstance(body, dict) and body.get("action") in ("save", "apply", "preview"), "操作无效")
        config = body["config"]
        data = snapshot(config)
        if body["action"] == "preview":
            return JsonResponse(data)
        apply = body["action"] == "apply"
        with transaction.atomic():
            state = SiteState.objects.select_for_update().get(pk=1)
            if (state.current_id or 0) != body.get("base"):
                return JsonResponse({"error": "配置已更新，请刷新后重新核对"}, status=409)
            version = SiteVersion.objects.create(author=request.user, config=config, applied=apply)
            state.current = version
            if apply:
                state.preview = version
            state.save()
            Event.objects.create(actor=request.user.pk, action=f"站点配置 #{version.pk} " + ("应用演练" if apply else "保存草稿"))
        return JsonResponse({"version": version.pk})
    except (ValueError, KeyError, TypeError) as exc:
        return JsonResponse({"error": str(exc)}, status=400)
