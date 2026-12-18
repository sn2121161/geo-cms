import json
import re
from pathlib import Path

from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from cms.contract import CATEGORIES, SLUG, parse, references, render, sha
from cms.models import Article, Asset


class Command(BaseCommand):
    help = "只读源目录，全量导入隔离库并输出私有核对清单"

    def add_arguments(self, parser):
        parser.add_argument("source", type=Path)
        parser.add_argument("report", type=Path)
        parser.add_argument("--compare-to", type=Path)

    @transaction.atomic
    def handle(self, source, report, compare_to, **options):
        from django.conf import settings
        from cms.evidence import guard_disk
        guard_disk(settings.BASE_DIR)
        root = source / "src/content/articles"
        rows = []
        visible = set()
        errors = []
        for file in sorted(root.rglob("*.md")):
            slug = file.relative_to(root).with_suffix("").as_posix()
            try:
                if not re.fullmatch(SLUG, slug) or not file.resolve().is_relative_to(root.resolve()):
                    raise ValueError("路径无效")
                raw = file.read_bytes()
                data = parse(raw.decode())
                meta = data["meta"]
                category = next(k for k, v in CATEGORIES.items() if v == meta["category"])
                state = "历史已审" if meta.get("reviewStatus") == "reviewed" and meta.get("draft", False) is False else "草稿"
                if parse(render(data)) != data:
                    raise ValueError("导出内容不一致")
                article, new = Article.objects.get_or_create(slug=slug, defaults={
                    "category": category, "data": data, "baseline": sha(raw), "status": state})
                if new:
                    article.save_revision()
                if article.baseline != sha(raw) or article.data != data:
                    raise ValueError("源文件或本地版本变化，禁止覆盖")
                snapshot = article.latest_revision.content["data"]
                if snapshot != data:
                    raise ValueError("修订差异")
                if state == "历史已审":
                    visible.add(article.url)
                assets = {}
                images, links = references(data)
                for path in sorted(images):
                    if not re.fullmatch(r"/images/" + SLUG + r"\.webp", path):
                        raise ValueError("图片路径异常")
                    pic = source / "public" / path[1:]
                    if not pic.resolve().is_relative_to((source / "public/images").resolve()):
                        raise ValueError("图片越界")
                    binary = pic.read_bytes()
                    assets[path] = sha(binary)
                    asset, fresh = Asset.objects.get_or_create(path=path, defaults={
                        "category": category, "digest": sha(binary), "alt": meta["title"]})
                    png = pic.with_suffix(".png")
                    if fresh:
                        asset.image.save(pic.name, ContentFile(binary))
                        if png.is_file() and not png.is_symlink():
                            asset.original.save(png.name, ContentFile(png.read_bytes()))
                    with asset.image.open() as stored:
                        if sha(stored.read()) != assets[path]:
                            raise ValueError("图片差异")
                    if asset.original:
                        with asset.original.open() as stored:
                            assets[png.name] = sha(stored.read())
                        if sha(png.read_bytes()) != assets[png.name]:
                            raise ValueError("原图差异")
                if compare_to:
                    target = compare_to / file.relative_to(source)
                    if target.is_symlink() or target.resolve() == file.resolve() or target.read_bytes() != raw:
                        raise ValueError("仅允许写入未改动的隔离副本")
                    if state == "历史已审":
                        target.write_bytes(render(snapshot).encode())
                rows.append(dict(url=article.url, status=state, revision=article.latest_revision_id,
                                 source=sha(raw), body=sha(data["body"]), meta=sha(meta),
                                 faq=len(meta.get("faqs", [])), sources=len(meta["sources"]),
                                 assets=assets, links=sorted(links)))
            except Exception as exc:
                errors.append(f"{slug} · {exc}")
        if not rows or errors:
            raise CommandError("\n".join(errors) or "源目录为空")
        for row in rows:
            row["unpublished"] = [link for link in row["links"] if link not in visible]
        report.write_text(json.dumps(rows, indent=2, ensure_ascii=False))
        self.stdout.write(f"{len(rows)} 篇，历史已审 {len(visible)} 篇，需核查链接 {sum(bool(r['unpublished']) for r in rows)} 篇")
