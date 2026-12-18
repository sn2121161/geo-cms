"""Astro front matter v1. All internal fields live outside meta."""
import hashlib
import json
import re
from datetime import date
from urllib.parse import urlsplit

import nh3
import yaml
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from markdown_it import MarkdownIt

CATEGORIES = {"cases": "案例分析", "guides": "法规解读", "checklists": "风险清单"}
FIELDS = ("title description tldr productType category pubDate updatedDate verifiedDate "
          "reviewedDate reviewStatus draft revisions markets tags faqs sources heroImage").split()
PAIRS = {"faqs": ("q", "a"), "sources": ("name", "url"), "revisions": ("date", "summary")}
SLUG = r"[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*"
MD = MarkdownIt("commonmark", {"html": False}).enable("table")
https = URLValidator(schemes=["https", "http"])


def sha(value):
    if not isinstance(value, bytes):
        value = json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(value).hexdigest()


def parse(raw):
    match = re.fullmatch(r"---\r?\n(.*?)\r?\n---\r?\n(.*)", raw, re.S)
    if not match:
        raise ValueError("缺少 YAML 头")
    meta = json.loads(json.dumps(yaml.safe_load(match[1]), default=str, ensure_ascii=False))
    if not isinstance(meta, dict) or set(meta) - set(FIELDS):
        raise ValueError("存在未映射字段")
    return {"meta": meta, "body": match[2]}


def render(data):
    meta = {k: data["meta"][k] for k in FIELDS if k in data["meta"]}
    for key, fields in PAIRS.items():
        if key in meta:
            meta[key] = [{k: row[k] for k in fields} for row in meta[key]]
    return "---\n" + yaml.safe_dump(meta, allow_unicode=True, sort_keys=False, width=4096) + "---\n" + data["body"]


def references(data):
    images = set()
    links = set()
    if data["meta"].get("heroImage"):
        images.add(data["meta"]["heroImage"])
    for token in MD.parse(data["body"]):
        for child in token.children or []:
            if child.type == "image":
                images.add(child.attrGet("src"))
            if child.type == "link_open":
                href = child.attrGet("href")
                if href.startswith("#"):
                    continue
                url = urlsplit(href)
                if url.scheme and url.scheme not in ("http", "https"):
                    raise ValueError("链接协议无效")
                if not url.scheme or url.hostname == "oversea-observe.online":
                    links.add(url.path.rstrip("/") + "/")
    return images, links


def validate(data):
    meta = data["meta"]
    for k in ("title", "description", "tldr", "productType", "pubDate", "category", "markets", "sources"):
        if not meta.get(k):
            raise ValueError("请补充 " + k)
    if not data["body"].strip():
        raise ValueError("正文为空")
    if re.search(r"<[!/?a-zA-Z]|\]\(\s*(?:javascript|data|file):", render(data), re.I):
        raise ValueError("请移除原始 HTML 或危险链接")
    for key in ("pubDate", "updatedDate", "verifiedDate", "reviewedDate"):
        if key in meta:
            date.fromisoformat(meta[key])
    for name, fields in PAIRS.items():
        for row in meta.get(name, []):
            if any(not row[field].strip() for field in fields):
                raise ValueError("请补全 " + name)
    for row in meta["sources"]:
        try:
            https(row["url"])
        except ValidationError:
            raise ValueError("来源 URL 无效")
    for path in references(data)[0]:
        if not re.fullmatch(r"/images/" + SLUG + r"\.webp", path):
            raise ValueError("图片必须为 /images/ 下的 WebP")


def preview(body):
    return nh3.clean(MD.render(body), url_schemes={"https", "http"})
