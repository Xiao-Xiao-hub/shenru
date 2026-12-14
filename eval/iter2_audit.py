"""导出开发集失分证据；自动分类仅为初筛，最终意见另行人工核对。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from eval.e5_pack import anchors_in, article
from shenru.build import build
from shenru.store import Store

ROOT = Path(__file__).resolve().parents[1]


def read_jsonl(path):
    return [json.loads(x) for x in Path(path).read_text(encoding="utf-8-sig").splitlines() if x.strip()]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", type=Path, required=True)
    ap.add_argument("--gold", type=Path, required=True)
    ap.add_argument("--db", type=Path, help="复用本任务已构建的原文数据库")
    ap.add_argument("--partial", action="store_true", help="从正在写入的正式评审缓存导出已知失分，不能当作最终成绩")
    a = ap.parse_args()
    qs = {q["id"]: q for q in read_jsonl(a.gold)}
    snapshots = {r["id"]: r["pack"] for f in a.dir.glob("*-snapshot.json") if not f.name.startswith("候选")
                 for r in json.loads(f.read_text(encoding="utf-8"))}
    scores = {f.stem.removeprefix("e5-score-e5-answers-"): json.loads(f.read_text(encoding="utf-8"))
              for f in a.dir.glob("e5-score-*.json")}
    answers = {f.stem.removeprefix("e5-answers-"): {r["id"]: r for r in read_jsonl(f)}
               for f in a.dir.glob("e5-answers-*.jsonl")}
    cache_file = a.dir / "e5-judge-cache.jsonl"
    cache = {r["key"]: r["verdict"] for r in read_jsonl(cache_file)} if cache_file.exists() else {}
    def verdict(q, answer):
        key = hashlib.sha256(json.dumps(["glm-5.3", q["id"], q["key_points"], q.get("must_not"), answer], ensure_ascii=False).encode()).hexdigest()[:24]
        return cache.get(key)
    if a.partial:
        for name, rows in answers.items():
            if name in scores:
                continue
            partial = []
            for qid, answer in rows.items():
                q = qs[qid]
                v = verdict(q, answer.get("answer") or "")
                if v is None:
                    continue
                strict = (v["refused"] and not any(v["must_not"])) if q["type"] == "unanswerable" else (all(v["key_points"]) and not any(v["must_not"]) and bool(v["key_points"]))
                partial.append({"id": qid, "strict": strict})
            scores[name] = {"rows": partial}
    store = Store(a.db) if a.db else Store()
    if not a.db:
        build(store, ROOT / "data/seed", ROOT / "data/raw")
    out = []
    for qid, q in qs.items():
        failures = {name: next((r for r in score["rows"] if r["id"] == qid), {}) for name, score in scores.items()}
        failures = {name: r for name, r in failures.items() if r and r.get("strict") is not True}
        if not failures:
            continue
        pack = snapshots[qid]
        gold = {article(x) for x in q["anchors"]}
        missing_pack = sorted(gold - anchors_in(pack))
        missing_required = sorted(gold - anchors_in(pack.get("作答要点", {}).get("必须写", [])))
        sources = {}
        for anchor in q["anchors"]:
            asset, _, _ = anchor.partition("#")
            if asset.startswith("R") and asset[1:].isdigit():
                path = ROOT / "data/raw/reports" / asset / "text.md"
                sources[asset] = path.read_text(encoding="utf-8-sig") if path.exists() else "未找到原始报告"
            else:
                n = store.get_node(anchor) or store.get_node(article(anchor))
                raw = store.get_anchor(anchor)
                if n:
                    sources[anchor] = n.props
                elif raw:
                    sources[anchor] = raw
                elif asset.startswith("P"):
                    n = store.get_node("PC." + asset)
                    sources[anchor] = n.props if n else "未找到案例"
                else:
                    sources[anchor] = "未找到精确锚点"
        out.append({"id": qid, "question": q, "初筛": "A" if missing_pack else "B" if missing_required else "C",
                    "缺依据锚点": missing_pack, "缺必须写锚点": missing_required,
                    "评分": failures, "评审逐点": {name: verdict(q, answers[name][qid].get("answer") or "") for name in failures},
                    "回答": {name: answers[name][qid] for name in failures},
                    "依据包": pack, "原文": sources})
    path = a.dir / ("开发失分证据-评分中.json" if a.partial else "开发失分证据.json")
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"已导出 {len(out)} 道开发失分题：{path}")


if __name__ == "__main__":
    main()
