"""开发集固定种子抽样复判，沿用正式 Judge 提示，不替换正式结果。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import time
import urllib.request

from eval.e5_qa import Judge


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--directory", type=Path, required=True)
    ap.add_argument("--gold", type=Path, required=True)
    ap.add_argument("--seed", type=int, default=20261118)
    a = ap.parse_args()
    gold = {q["id"]: q for q in (json.loads(x) for x in a.gold.read_text(encoding="utf-8-sig").splitlines() if x.strip())}
    pool = []
    for f in sorted(a.directory.glob("e5-answers-*.jsonl")):
        score = json.loads((a.directory / f"e5-score-{f.stem}.json").read_text(encoding="utf-8"))
        rows = {r["id"]: r for r in score["rows"]}
        for r in map(json.loads, f.read_text(encoding="utf-8").splitlines()):
            if rows[r["id"]].get("strict") is None or not r.get("answer"):
                raise RuntimeError("正式作答或评分尚未完成，不能抽样")
            pool.append({"file": f.name, "id": r["id"], "answer": r["answer"], "formal_strict": rows[r["id"]]["strict"]})
    pool.sort(key=lambda r: (r["file"], r["id"]))
    samples = random.Random(a.seed).sample(pool, 60)
    key = os.environ["DEEPSEEK_API_KEY"]
    req = urllib.request.Request("https://api.deepseek.com/v1/models", headers={"Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(req, timeout=60) as response:
        models = [m["id"] for m in json.loads(response.read())["data"]]
    model = "deepseek-flash"  # 2026-11-21 起不用 deepseek-v4-pro（更旧、更贵）；历史结果是用它跑的
    judge = Judge("https://api.deepseek.com/v1", model, key, a.directory / "噪声复判缓存.jsonl")
    output = {"随机种子": a.seed, "候选回答数": len(pool), "评审模型": model, "模型列表": models, "样本": []}
    path = a.directory / "评审噪声.json"
    judge.prefetch([(gold[item["id"]], item["answer"]) for item in samples], workers=4)
    for item in samples:
        q = gold[item["id"]]
        verdict = None
        for attempt in range(10):
            verdict = judge.judge(q, item["answer"])
            if verdict is not None:
                break
            time.sleep(min(10 * (attempt + 1), 60))
        if verdict is None:
            raise RuntimeError("复判仍有缺项，缓存已保留")
        strict = (verdict["refused"] and not sum(verdict["must_not"])) if q["type"] == "unanswerable" else (
            all(verdict["key_points"]) and not sum(verdict["must_not"]) and bool(verdict["key_points"]))
        output["样本"].append({"文件": item["file"], "题号": item["id"],
            "回答SHA256": hashlib.sha256(item["answer"].encode()).hexdigest(),
            "正式严格正确": item["formal_strict"], "复判严格正确": strict,
            "一致": strict == item["formal_strict"], "复判": verdict})
        output["已评"] = len(output["样本"])
        output["一致率"] = sum(r["一致"] for r in output["样本"]) / len(output["样本"])
        path.write_text(json.dumps(output, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"复判 {output['已评']}/60：{item['id']}，一致={strict == item['formal_strict']}", flush=True)


if __name__ == "__main__":
    main()
