"""Create a disposable Astro project from a trusted checkout without copying articles."""
import re
import shutil
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from cms.contract import render
from cms.management.commands.demo_content import sample
from cms.management.commands.site_demo import ROOT


class Command(BaseCommand):
    help = "首次建立本机合成站点，传入可信的第三期 geo 项目目录"

    def add_arguments(self, parser):
        parser.add_argument("source", type=Path)

    def handle(self, source, **options):
        if not settings.LOCAL or ROOT.exists():
            raise CommandError("只允许在本机新建副本，不覆盖已有目录")
        if not (source / "src/lib/directory.ts").is_file():
            raise CommandError("请使用含第三期前端代码的 geo 目录")
        ROOT.mkdir(mode=0o700, parents=True)
        for directory in ["src/components", "src/layouts", "src/lib", "src/pages", "scripts"]:
            shutil.copytree(source / directory, ROOT / directory)
        for file in ("package.json", "package-lock.json", "astro.config.mjs", "tsconfig.json",
                     "src/content.config.ts", "public/robots.txt", "public/images/brand-share.png",
                     "public/favicon.ico", "public/favicon.svg"):
            (ROOT / file).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / file, ROOT / file)
        (ROOT / "src/data/geo").mkdir(parents=True)
        (ROOT / "public/llms.txt").write_text("# 出海合规观察 · 合成演练\n")
        layout = ROOT / "src/layouts/Base.astro"
        content = re.sub(r"<!-- Cloudflare Web Analytics -->.*?<!-- End Cloudflare Web Analytics -->",
                         "", layout.read_text(), flags=re.S)
        layout.write_text(content.replace(">出海合规观察</a>", ">出海合规观察 · 演练</a>"))
        site = ROOT / "src/lib/site.ts"
        site.write_text(re.sub(r"(phone|email): '[^']*'", r"\1: '演练未提供'", site.read_text()))
        folder = ROOT / "src/content/articles"
        folder.mkdir(parents=True)
        for i in range(4):
            _, data = sample(i)
            data["meta"].update(markets=["欧盟"], draft=i == 3,
                                reviewStatus="pending" if i == 3 else "reviewed")
            (folder / f"demo-{i+1}.md").write_text(render(data))
        (ROOT / ".synthetic").touch()
        self.stdout.write("副本已准备，请在 .local/showcase 安装锁定依赖。")
