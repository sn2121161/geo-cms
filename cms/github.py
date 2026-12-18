"""GitHub port. No credential discovery and no production transport in this build."""
import base64
import re
from urllib.parse import quote

from .contract import SLUG, sha
from .models import Asset


class Blocked(Exception):
    """Requires human review. Never retry a policy failure."""


class GitHub:
    def __init__(self, request):
        # Inject a repository-scoped HTTP transport. Tests supply a fake.
        self.request = request

    def prepare(self, batch):
        if not batch.head or batch.state not in {"待合并", "待回执"}:
            raise Blocked("尚无可提交清单")
        files = {}
        manifests = [item.manifest for item in batch.items.order_by("article_id")]
        if sha(manifests) != batch.head:
            raise Blocked("清单变化")
        for m in manifests:
            path = m["file"]
            if not re.fullmatch("src/content/articles/" + SLUG + r"\.md", path):
                raise Blocked("越界路径")
            files[path] = (m["markdown"].encode(), m["baseline"])
            for path, digest in m["assets"].items():
                if not re.fullmatch("public/images/" + SLUG + r"\.webp", path):
                    raise Blocked("越界素材")
                asset = Asset.objects.get(path=path.removeprefix("public"))
                with asset.image.open() as f:
                    binary = f.read()
                if sha(binary) != digest:
                    raise Blocked("附件变化")
                files[path] = (binary, digest)
        return files

    def open_pr(self, batch):
        files = self.prepare(batch)
        branch = "cms/" + batch.head
        main = self.request("GET", "commits/main")
        base = main["sha"]
        changes = []
        for path, (data, baseline) in sorted(files.items()):
            current = self.request("GET", f"contents/{quote(path)}?ref={base}")
            if current is not None:
                if current.get("encoding") != "base64":
                    raise Blocked("无法核对基线")
                existing = base64.b64decode(current["content"])
                if existing == data:
                    continue
                if sha(existing) != baseline:
                    raise Blocked("公开文件已被修改")
            elif baseline and path.endswith(".md"):
                raise Blocked("公开文件已移除")
            changes.append((path, data))
        if not changes:
            raise Blocked("无变更，请核对是否已合并")
        tree = []
        for path, data in changes:
            blob = self.request("POST", "git/blobs", {
                "encoding": "base64", "content": base64.b64encode(data).decode()})
            tree.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
        root = self.request("POST", "git/trees", {
            "base_tree": main["commit"]["tree"]["sha"], "tree": tree})
        ref = self.request("GET", "git/ref/heads/" + branch)
        if ref:
            head = ref["object"]["sha"]
            commit = self.request("GET", "git/commits/" + head)
            if commit["tree"]["sha"] != root["sha"] or [x["sha"] for x in commit["parents"]] != [base]:
                raise Blocked("分支与批次不一致")
        else:
            head = self.request("POST", "git/commits", {
                "message": "Update approved articles", "tree": root["sha"], "parents": [base]})["sha"]
            self.request("POST", "git/refs", {"ref": "refs/heads/" + branch, "sha": head})
        prs = self.request("GET", "pulls?state=all&head=sn2121161:" + branch)
        pr = prs[0] if prs else self.request("POST", "pulls", {
            "base": "main", "head": branch, "title": "更新已审核文章"})
        if pr["state"] != "open" or pr["head"]["sha"] != head or pr["base"]["ref"] != "main":
            raise Blocked("PR 状态异常")
        return pr["number"], head, base

    def merge(self, number, head, base):
        pr = self.request("GET", f"pulls/{number}")
        if (pr["head"]["sha"] != head or pr["base"]["ref"] != "main"
                or pr["state"] != "open" or pr["mergeable"] is not True
                or self.request("GET", "commits/main")["sha"] != base):
            raise Blocked("PR 冲突或基线变化")
        checks = self.request("GET", f"commits/{head}/check-runs")["check_runs"]
        if not any(c["name"] == "geo-content-check" and c["app"]["slug"] == "github-actions"
                   and c["conclusion"] == "success" for c in checks):
            raise Blocked("内容检查未通过")
        result = self.request("PUT", f"pulls/{number}/merge", {"sha": head})
        if not result.get("merged"):
            raise Blocked("合并未确认")
        return result["sha"]

    def deployment(self, merged):
        runs = self.request("GET", f"actions/workflows/deploy.yml/runs?branch=main&head_sha={merged}")
        for run in runs["workflow_runs"]:
            if run["head_sha"] == merged and run["head_branch"] == "main" and run["event"] == "push":
                if self.request("GET", "commits/main")["sha"] != merged:
                    raise Blocked("主分支已更新，请人工核实")
                return run["id"], run["conclusion"]
        return None, None
