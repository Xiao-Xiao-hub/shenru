"""E3 评测：在带缺陷的材料包上跑核查引擎，与缺陷目录给出的预期比较。

本脚本直接把“事实”交给引擎（不经过文件）。经过“生成文件 → 解析 → 核查”的端到端版本见 e3_files.py。
指标：
  问题检出（义务一级）：预期有问题的义务是否被判为有问题 → 查准、查全、F1
  状态一致率：预期列出的每条义务，引擎给的状态是否完全相同
  结论准确率：材料包的总结论（可作业/需补证/不得作业）是否与“按预期状态聚合出的结论”一致
用法：python -m eval.e3_check [--n 60]
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from shenru.build import build
from shenru.reason.check import check_job
from shenru.store import Store

from .e3_defects import PROBLEM, expected_decision, make_case, sample_cases

ROOT = Path(__file__).resolve().parents[1]


def run(n: int = 60, transform=None) -> dict:
    """transform(case_id, facts, store) -> facts：把事实先变成文件再读回来（端到端）；不给就直接用事实。"""
    store = Store()
    build(store, ROOT / "data/seed", ROOT / "tests/_no_raw")
    severity = {o.node_id: o.props["severity"] for o in store.nodes("Obligation")}
    tp = fp = fn = same = total = decision_ok = 0
    rows = []
    cases = sample_cases(n)
    for c in cases:
        facts, expect = make_case(c["defects"])
        if transform:
            facts = transform(c["id"], facts, store)
        store.put_job(c["id"], "permit_check", c["id"], {}, facts)
        store.db.commit()
        res = check_job(store, c["id"], persist=False)
        got = {r["obligation"]: r["status"] for r in res["results"]}
        exp_bad = {k for k, v in expect.items() if v in PROBLEM}
        got_bad = {k for k, v in got.items() if v in PROBLEM}
        tp += len(exp_bad & got_bad)
        fp += len(got_bad - exp_bad)
        fn += len(exp_bad - got_bad)
        same += sum(got.get(k) == v for k, v in expect.items())
        total += len(expect)
        # 预期结论：其余义务按合规底稿处理（满足/不适用/需现场确认），只把预期的问题带进去聚合
        exp_decision = expected_decision(expect, severity)
        decision_ok += res["decision"] == exp_decision
        rows.append({"id": c["id"], "defects": c["defects"], "decision": res["decision"], "expected_decision": exp_decision,
                     "missed": sorted(exp_bad - got_bad), "extra": sorted(got_bad - exp_bad)})
    p = tp / (tp + fp) if tp + fp else 1.0
    r = tp / (tp + fn) if tp + fn else 1.0
    return {"cases": len(cases), "clean_cases": sum(1 for c in cases if not c["defects"]),
            "defect_instances": sum(len(c["defects"]) for c in cases),
            "precision": round(p, 4), "recall": round(r, 4), "f1": round(2 * p * r / (p + r), 4) if p + r else 0.0,
            "status_match": round(same / total, 4) if total else 1.0, "decision_accuracy": round(decision_ok / len(cases), 4),
            "rows": rows}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=60)
    a = ap.parse_args()
    res = run(a.n)
    out = ROOT / "eval/results"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"e3-engine-{time.strftime('%Y%m%d-%H%M%S')}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print({k: v for k, v in res.items() if k != "rows"})
    for row in res["rows"]:
        if row["missed"] or row["extra"] or row["decision"] != row["expected_decision"]:
            print("  不一致:", row)


if __name__ == "__main__":
    main()
