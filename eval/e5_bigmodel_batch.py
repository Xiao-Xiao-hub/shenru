"""执行大模型对照任务；原有结果只读，新增回答按断点续跑。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from datetime import datetime

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "eval/results"
GLM = "https://open.bigmodel.cn/api/coding/paas/v4"
RAW = str(ROOT / "data/raw")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", choices=["dsflash", "glm53"])
    parser.add_argument("--answers-only", action="store_true")
    a = parser.parse_args()
    os.environ.update(PYTHONIOENCODING="utf-8", SHENRU_EMBED_CACHE=os.environ.get("SHENRU_EMBED_CACHE") or str(ROOT / "models/embed"),
                      SHENRU_EMBED_OFFLINE="1", CUDA_VISIBLE_DEVICES="-1")
    logdir = RESULTS / "bigmodel-logs"
    logdir.mkdir(exist_ok=True)
    journal = RESULTS / "e5-bigmodel-execution.jsonl"

    def execute(args, label):
        cmd = [sys.executable, "-m", *args]
        start = datetime.now().astimezone().isoformat()
        with (logdir / f"{label}.log").open("a", encoding="utf-8") as log:
            result = subprocess.run(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
        with journal.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"label": label, "command": cmd, "started": start,
                "finished": datetime.now().astimezone().isoformat(), "exit_code": result.returncode}, ensure_ascii=False) + "\n")
        print(f"{label}：退出码 {result.returncode}", flush=True)
        if result.returncode:
            raise SystemExit(f"命令失败，请检查 {logdir / (label + '.log')}")

    groups = [("dsflash", "deepseek-flash", "https://api.deepseek.com/v1", "DEEPSEEK_API_KEY", m)
              for m in ("closed", "rag", "tools", "pack", "web", "webpack")]
    groups += [("glm53", "glm-5.3", GLM, "GLM_API_KEY", m) for m in ("web", "webpack")]
    if a.only:
        groups = [g for g in groups if g[0] == a.only]
    for prefix, model, base, key, mode in groups:
        name = f"{prefix}-{mode}"
        args = ["eval.e5_run", "--mode", mode, "--base", base, "--model", model,
                "--key-env", key, "--name", name, "--raw", RAW, "--concurrency", "4"]
        if mode in ("pack", "webpack"):
            args += ["--embed"]
        if prefix == "dsflash" and mode in ("closed", "rag", "tools", "pack"):
            execute(args + ["--limit", "3"], name + "-smoke")
            rows = [json.loads(x) for x in (RESULTS / f"e5-answers-{name}.jsonl").read_text(encoding="utf-8").splitlines()]
            for row in rows:
                assert {"id", "answer", "seconds", "tool_calls"} <= row.keys()
                assert isinstance(row["answer"], str) and isinstance(row["tool_calls"], list)
        execute(args, name)
        path = RESULTS / f"e5-answers-{name}.jsonl"
        rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
        if any(r.get("error") or not r.get("answer") for r in rows):
            backup = RESULTS / f"e5-answers-{name}.before-retry.jsonl"
            if not backup.exists():
                backup.write_bytes(path.read_bytes())
            execute(args, name + "-retry")

    if a.answers_only:
        return
    names = [f"{p}-{m}" for p, _, _, _, m in groups] + ["local-pack", "local-rag", "local-closed"]
    for name in names:
        answer = RESULTS / f"e5-answers-{name}.jsonl"
        score = RESULTS / f"e5-score-e5-answers-{name}.json"
        if not answer.exists() or score.exists():
            continue
        args = ["eval.e5_judge_retry", "--answers", str(answer), "--raw", RAW, "--judge-base", GLM,
                "--judge-model", "glm-5.3", "--judge-key-env", "GLM_API_KEY", "--judge-workers", "4"]
        execute(args, name + "-score")
        data = json.loads(score.read_text(encoding="utf-8"))
        if any(r.get("strict") is None for r in data["rows"]):
            execute(args, name + "-score-retry")
    print("回答与评分批次执行完毕", flush=True)


if __name__ == "__main__":
    main()
