"""未来在本机运行现有评测。默认只输出计划；所有新答卷和评分均写 dist。"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from eval.pack_iter3 import questions

from .common import ROOT, dump
from .convert import lines
from .screen import checks


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--split", choices=["dev100", "heldout", "blind_a", "blind_b"], default="dev100"
    )
    ap.add_argument("--model", required=True)
    ap.add_argument("--backend", choices=["ollama", "vllm"], default="ollama")
    ap.add_argument("--tag", required=True, help="本次新答卷的目录名")
    ap.add_argument("--run", action="store_true")
    ap.add_argument(
        "--score", action="store_true", help="使用既有冻结原口径打分，需单独评测预算"
    )
    a = ap.parse_args()
    if not a.tag or Path(a.tag).name != a.tag or a.tag in (".", ".."):
        ap.error("tag 必须是目录名")
    dest = ROOT / "dist/finetune-eval" / a.tag / a.split
    gold = dest / "gold.jsonl"
    if a.split == "dev100":
        items = [*questions("old40"), *questions("tune")]
    else:
        filename = {
            "heldout": "e5_qa_heldout.jsonl",
            "blind_a": "blind/e5_qa_blind_a.jsonl",
            "blind_b": "blind/e5_qa_blind_b.jsonl",
        }[a.split]
        items = [
            json.loads(l)
            for l in (ROOT / "data/eval" / filename)
            .read_text(encoding="utf-8-sig")
            .splitlines()
            if l
        ]
    base = (
        "http://127.0.0.1:11434/v1"
        if a.backend == "ollama"
        else "http://127.0.0.1:8000/v1"
    )
    cmd = [
        sys.executable,
        "-m",
        "eval.e5_run",
        "--mode",
        "pack",
        "--plan",
        "--embed",
        "--pack-budget",
        "8500",
        "--max-steps",
        "6",
        "--model",
        a.model,
        "--backend",
        a.backend,
        "--base",
        base,
        "--gold",
        str(gold),
        "--out-dir",
        str(dest),
        "--name",
        "sft",
        "--reasoning-effort",
        "none",
        "--max-tokens",
        "4096",
        "--concurrency",
        "1",
    ]
    answers = dest / "e5-answers-sft.jsonl"
    judge_url = os.environ.get("FINETUNE_GLM_AUTHORIZED_URL", "")
    if (
        a.run
        and a.score
        and judge_url
        not in (
            "https://open.bigmodel.cn/api/paas/v4",
            "https://open.bigmodel.cn/api/coding/paas/v4",
        )
    ):
        ap.error("请先设置已获授权的 FINETUNE_GLM_AUTHORIZED_URL")
    judge = [
        sys.executable,
        "-m",
        "eval.e5_qa",
        "--gold",
        str(gold),
        "--answers",
        str(answers),
        "--out",
        str(dest),
        "--judge-base",
        judge_url or "<获授权的智谱端点>",
        "--judge-model",
        "glm-5.3",
        "--judge-key-env",
        "GLM_API_KEY",
        "--judge-workers",
        "1",
    ]
    print("评测题数", len(items), "作答命令", cmd, "评分命令", judge)
    if not a.run:
        return
    manifest = {"model": a.model, "backend": a.backend, "split": a.split, "cmd": cmd}
    config = dest / "config.json"
    if config.exists() and json.loads(config.read_text()) != manifest:
        ap.error("本目录已有其他配置的答卷")
    dest.mkdir(parents=True, exist_ok=True)
    config.write_text(dump(manifest))
    lines(gold, items)
    subprocess.run(cmd, cwd=ROOT, check=True)
    if a.score:
        subprocess.run(judge, cwd=ROOT, check=True)
    data = {r["id"]: r for r in map(json.loads, answers.read_text().splitlines())}
    from eval.pack_iter4 import measure

    summary = measure(items, data)["总体"]
    diagnostics = {
        "规划合格题": sum(
            bool((r.get("plan") or {}).get("queries")) for r in data.values()
        ),
        "总题数": len(items),
        "空答题": sum(not r["answer"].strip() for r in data.values()),
        "依据全中题": summary["all"],
        "标准锚点全中题": summary["all_anchors"],
        "清单含标准锚点数": summary["hit"],
        "标准锚点数": summary["total"],
    }
    total_points = covered = 0
    for r in data.values():
        for t in r.get("tool_results", []):
            if t["tool"] != "regulation_lookup":
                continue
            for point in json.loads(t["result"]).get("作答要点", {}).get("必须写", []):
                total_points += 1
                probe = {
                    "answer": r["answer"],
                    "missing": False,
                    "plan": '["覆盖核验"]',
                    "views": [{"result": {"作答要点": {"必须写": [point]}}}],
                }
                covered += not any(s.startswith("必须写未") for s in checks(probe))
    diagnostics.update(回答逐字覆盖点数=covered, 工具要求点数=total_points)
    score = dest / "e5-score-e5-answers-sft.json"
    if score.exists():
        judged = json.loads(score.read_text())
        unans = [
            r
            for r in judged["rows"]
            if r["type"] == "unanswerable" and r.get("refused")
        ]
        diagnostics.update(
            拒答样本数=len(unans),
            拒答后命中禁止内容题数=sum(bool(r.get("must_not_hit")) for r in unans),
            分题型=judged["分题型"],
        )
    (dest / "diagnostics.json").write_text(dump(diagnostics))
    print(diagnostics)


if __name__ == "__main__":
    main()
