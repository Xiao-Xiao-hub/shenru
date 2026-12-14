"""E1 违法情形认定评测：处罚文书的事实 → 被违反的条款（条一级）。

真值：处罚文书里政府认定的“违反的条款”，经引用解析落到行为发生时有效的条款节点。
切分：测试取日期在切分日及以后且日期来源非公开日的案件，只对有图内有效金标的案件计分。
严格口径的类比与选参只用日期早于切分日的案件。legacy 复现以测试候选集的补集作历史池的原口径。
指标：选中集合的查准/查全/F1（微平均）、首位命中率、MRR、时效正确率（选中条款所属文件在行为日期是否有效）。
用法：python -m eval.e1_violation [--split 2025-01-01] [--history-policy strict|legacy] [--raw data/raw] [--out eval/results]
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

from shenru.build import build
from shenru.onto.cases import ingest_penalties, read_manifest
from shenru.reason.violation import ViolationEngine, article_of
from shenru.store import Node, Store, valid_on

ROOT = Path(__file__).resolve().parents[1]

CONFIGS: dict[str, dict[str, Any]] = {
    "本方法（条文匹配 + 案例类比 + 跨版本迁移）": {},
    "去掉跨版本迁移": {"use_alignment": False},
    "去掉案例类比（只做条文匹配）": {"use_exemplars": False},
    "去掉日期筛选（所有版本的条文一起检索）": {"date_filter": False},
    "只做条文匹配且不筛日期（相当于普通检索）": {"use_exemplars": False, "date_filter": False},
}


def load_store(raw: Path) -> Store:
    s = Store()
    build(s, ROOT / "data/seed", raw)
    v = s.new_version("eval", "装入处罚案例")
    ingest_penalties(s, v, read_manifest(raw / "penalties/manifest.jsonl"))
    s.db.commit()
    return s


def gold_articles(store: Store, case_id: str, in_scope_docs: set[str]) -> set[str]:
    return {article_of(e.dst) for e in store.edges(src=case_id, rel="violates")
            if e.dst.split("#")[0] in in_scope_docs and e.props.get("in_force", True)}


def split_cases(cases: dict[str, Node], split: str, policy: str) -> tuple[list[str], set[str]]:
    test = sorted(cid for cid, case in cases.items() if (case.props.get("date") or "") >= split
                  and case.props.get("date_source") != "publish")
    if policy == "legacy":
        return test, set(cases) - set(test)
    if policy == "strict":
        return test, {cid for cid, case in cases.items() if case.props.get("date") and case.props["date"] < split}
    raise ValueError(f"未知历史池口径 {policy}")


def evaluate(store: Store, split: str, cfg: dict[str, Any], history_policy: str = "strict") -> dict[str, Any]:
    cases = {n.node_id: n for n in store.nodes("PenaltyCase")}
    test, history = split_cases(cases, split, history_policy)
    eng = ViolationEngine(store, exemplar_ids=history, **cfg)
    scope = set(eng.docs)
    tp = fp = fn = top1 = n = stale = chosen_total = 0
    mrr = 0.0
    rows = []
    for cid in test:
        c = cases[cid]
        gold = gold_articles(store, cid, scope)
        if not gold:
            continue
        res = eng.determine(c.props["facts"], c.props["date"], industry=None)
        pred = [v["clause"] for v in res["violations"]]
        ranked = [a for a, _ in res["ranked"]]
        n += 1
        tp += len(set(pred) & gold)
        fp += len(set(pred) - gold)
        fn += len(gold - set(pred))
        top1 += bool(pred and pred[0] in gold)
        rank = next((i + 1 for i, a in enumerate(ranked) if a in gold), None)
        mrr += 1 / rank if rank else 0
        for a in pred:
            d = eng.docs[a.split("#")[0]]
            chosen_total += 1
            stale += not valid_on(d.valid_from, d.valid_to, c.props["date"])
        rows.append({"case": cid, "date": c.props["date"], "gold": sorted(gold), "pred": pred, "top5": ranked[:5]})
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    return {"n_test": n, "n_history": len(history), "precision": round(p, 3), "recall": round(r, 3),
            "f1": round(2 * p * r / (p + r), 3) if p + r else 0.0, "top1": round(top1 / n, 3) if n else 0.0,
            "mrr": round(mrr / n, 3) if n else 0.0,
            "temporal_validity": round(1 - stale / chosen_total, 3) if chosen_total else None, "rows": rows}


def tune_on_history(store: Store, split: str, history_policy: str = "strict") -> dict[str, Any]:
    """只用历史案例做留一法，选取阈值 tau 和近邻数 k。测试集不参与。"""
    cases = {n.node_id: n for n in store.nodes("PenaltyCase")}
    _, pool = split_cases(cases, split, history_policy)
    history = sorted(pool)
    best: tuple[float, dict[str, Any]] = (-1.0, {})
    grid = []
    for k in (4, 8, 12):
        eng = ViolationEngine(store, exemplar_ids=set(history), k=k)
        scope = set(eng.docs)
        runs = []
        for cid in history:
            gold = gold_articles(store, cid, scope)
            if gold and cases[cid].props.get("date"):
                eng.tau = 0.0
                res = eng.determine(cases[cid].props["facts"], cases[cid].props["date"], exclude={cid}, top=3)
                runs.append((gold, [(v["clause"], v["score"]) for v in res["violations"]]))
        for tau in (0.5, 0.6, 0.7, 0.8, 0.9):
            tp = fp = fn = 0
            for gold, scored in runs:
                pred = {a for a, sc in scored if scored and sc >= tau * scored[0][1]}
                tp += len(pred & gold); fp += len(pred - gold); fn += len(gold - pred)
            p, r = (tp / (tp + fp) if tp + fp else 0), (tp / (tp + fn) if tp + fn else 0)
            f1 = 2 * p * r / (p + r) if p + r else 0
            grid.append({"k": k, "tau": tau, "f1": round(f1, 3), "n": len(runs)})
            if f1 > best[0]:
                best = (f1, {"k": k, "tau": tau})
    return {"chosen": best[1], "history_loo_f1": round(best[0], 3), "grid": grid}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="2025-01-01")
    ap.add_argument("--history-policy", choices=("strict", "legacy"), default="strict",
                    help="strict 只用切分日前的历史案例，legacy 复现原结果")
    ap.add_argument("--raw", default=str(ROOT / "data/raw"))
    ap.add_argument("--out", default=str(ROOT / "eval/results"))
    a = ap.parse_args()
    store = load_store(Path(a.raw))
    tuned = tune_on_history(store, a.split, a.history_policy)
    print(f"历史案例留一法选参：{tuned['chosen']}（历史集 F1 {tuned['history_loo_f1']}，{tuned['grid'][0]['n']} 例）")
    results = {name: evaluate(store, a.split, tuned["chosen"] | cfg, a.history_policy) for name, cfg in CONFIGS.items()}
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = out / f"e1-{a.split}-{a.history_policy}-{stamp}.json"
    with path.open("x", encoding="utf-8") as stream:
        json.dump({"split": a.split, "history_policy": a.history_policy, "tuning": tuned, "results": results},
                  stream, ensure_ascii=False, indent=1)
    print(f"历史池 {a.history_policy}，切分日期 {a.split}；测试 {next(iter(results.values()))['n_test']} 例，历史案例 {next(iter(results.values()))['n_history']} 例")
    print(f"{'配置':<34}{'查准':>7}{'查全':>7}{'F1':>7}{'首位命中':>9}{'MRR':>7}{'时效正确':>9}")
    for name, r in results.items():
        print(f"{name:<34}{r['precision']:>7}{r['recall']:>7}{r['f1']:>7}{r['top1']:>9}{r['mrr']:>7}{str(r['temporal_validity']):>9}")


if __name__ == "__main__":
    main()
