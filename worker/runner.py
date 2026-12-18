"""Offline rehearsal. The input is data only. Never run a command from a job."""
import json
import sys


def sample(task):
    role = task["stage"]["role"]
    body = task["context"]["body"]
    return dict(ok=True, cents=0, tokens=0, text={
        "选题": "合成选题 · " + task["context"]["meta"]["title"],
        "法规": "演练材料，条款、时效及例外均待人工核实。",
        "编辑": body + "\n\n> 合成演练修订，请复核来源。\n",
        "核查": "演练未访问外部原文，请逐条核对引证。",
        "配图": "合成示意图建议 · 资料核对流程。替代文字 · 核对资料及版本。",
        "SEO/GEO": "摘要长度 %d 字，需人工复核内链。" % len(task["context"]["meta"].get("description", "")),
        "监测": "离线演练，不判断外部版本变化。",
    }[role])


if __name__ == "__main__":
    print(json.dumps(sample(json.load(sys.stdin)), ensure_ascii=False))
