"""第二轮留档入口；不改变题目、作答提示、评分提示或计分方法。"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "eval/results/iter2"


def run(args: list[str], log: Path) -> None:
    with log.open("a", encoding="utf-8") as f:
        f.write("\n运行：" + " ".join(args) + "\n")
        f.flush()
        subprocess.run([sys.executable, "-u", "-m", *args], cwd=ROOT, stdout=f, stderr=subprocess.STDOUT, check=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", required=True)
    ap.add_argument("--gold", type=Path, required=True)
    ap.add_argument("--label", default="dev")
    ap.add_argument("--judge-base", default="https://open.bigmodel.cn/api/coding/paas/v4")
    ap.add_argument("--judge-workers", type=int, default=2, help="首次评分并发；缺评时自动降为串行")
    ap.add_argument("--glm-concurrency", type=int, default=4, help="已确认限流后可降低 GLM 作答并发")
    ap.add_argument("--score-only", action="store_true", help="仅续跑评分；等待已有作答完整，不重新生成基线依据包")
    ap.add_argument("--score-model", choices=("dsflash", "glm53"), help="仅评分指定的一组已保存回答，须配合 --score-only")
    ap.add_argument("--report", action="store_true", help="冻结后报告阶段：覆盖率只取原题库其余 80 题")
    a = ap.parse_args()
    if a.score_model and not a.score_only:
        ap.error("--score-model 须配合 --score-only")
    out = RESULTS / a.stage
    out.mkdir(parents=True, exist_ok=True)
    os.environ.update(SHENRU_EMBED_CACHE=os.environ.get("SHENRU_EMBED_CACHE") or str(ROOT / "models/embed"), SHENRU_EMBED_OFFLINE="1", PYTHONIOENCODING="utf-8")
    common = ["--gold", str(a.gold), "--raw", str(ROOT / "data/raw")]
    if not a.score_only:
        (out / "运行信息.json").write_text(json.dumps({"stage": a.stage, "gold": str(a.gold), "label": a.label,
            "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
            "self_check": False, "embed": True, "glm_concurrency": a.glm_concurrency}, ensure_ascii=False, indent=2), encoding="utf-8")

    def coverage():
        coverage_args = ["--gold", str(ROOT / "data/eval/e5_qa.jsonl"), "--raw", str(ROOT / "data/raw"), "--report-only"] if a.report else [*common, "--all-dev"]
        run(["eval.e5_pack", *coverage_args, "--embed", "--out", str(out / f"{a.label}-pack.json"),
             "--snapshot", str(out / f"{a.label}-snapshot.json")], out / "覆盖率.log")
        print(f"{a.stage}：覆盖率已完成", flush=True)

    def answers(model, base, key, name):
        label = f"{a.label}-{name}"
        target = out / f"e5-answers-{label}.jsonl"
        for attempt in range(8):
            concurrency = a.glm_concurrency if name == "glm53" else 4
            run(["eval.e5_run", *common, "--mode", "pack", "--embed", "--concurrency", str(concurrency) if attempt == 0 else "1", "--base", base,
                 "--model", model, "--key-env", key, "--name", label, "--out-dir", str(out)], out / f"{name}-作答.log")
            rows = [json.loads(x) for x in target.read_text(encoding="utf-8").splitlines() if x.strip()]
            if all(r.get("answer") for r in rows):
                print(f"{a.stage}：{name} 作答完成，{len(rows)} 题", flush=True)
                return target
            time.sleep(min(15 * (attempt + 1), 60))
        raise RuntimeError(f"{name} 作答仍有失败，详见日志")

    def score(target):
        for attempt in range(12):
            run(["eval.e5_qa", *common, "--answers", str(target), "--judge-base", a.judge_base,
                 "--judge-model", "glm-5.3", "--judge-key-env", "GLM_API_KEY", "--judge-workers", str(a.judge_workers if attempt == 0 else 1),
                 "--out", str(out)], out / f"{target.stem}-评分.log")
            scored = json.loads((out / f"e5-score-{target.stem}.json").read_text(encoding="utf-8"))
            if all(r.get("strict") is not None for r in scored["rows"]):
                print(f"{a.stage}：{target.stem} 评分完成 {scored['总体']}", flush=True)
                break
            time.sleep(60)
        else:
            raise RuntimeError("评分仍有缺项，保留缓存以便恢复")

    if a.score_only:
        paths = [out / f"e5-answers-{a.label}-{name}.jsonl" for name in ([a.score_model] if a.score_model else ("dsflash", "glm53"))]
        expected = {json.loads(x)["id"] for x in a.gold.read_text(encoding="utf-8-sig").splitlines() if x.strip()}
        for target in paths:
            while True:
                try:
                    rows = [json.loads(x) for x in target.read_text(encoding="utf-8").splitlines() if x.strip()]
                    complete = {r["id"] for r in rows if r.get("answer") and not r.get("error")} == expected
                except (FileNotFoundError, json.JSONDecodeError):
                    complete = False
                if complete:
                    break
                time.sleep(15)
        for target in paths:
            score(target)
    else:
        def answers_and_score(*args):
            score(answers(*args))

        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            fs = [pool.submit(coverage),
                  pool.submit(answers_and_score, "deepseek-flash", "https://api.deepseek.com/v1", "DEEPSEEK_API_KEY", "dsflash"),
                  pool.submit(answers_and_score, "glm-5.3", a.judge_base, "GLM_API_KEY", "glm53")]
            for future in fs:
                future.result()



if __name__ == "__main__":
    main()
