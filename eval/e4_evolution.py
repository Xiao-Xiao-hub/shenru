"""E4 知识更新影响评测：按真实时间顺序重放知识更新，比较“选择性重算”和“全量重算”。

作业：E3 的 60 个材料包，作业日期分散到 2023—2026 年的四个时点（同一份材料放在不同日期）。
更新事件（标注真实 / 假设）：
  U1 真实  13 号令入库（2024-01-01 施行）
  U2 真实  GB 46768—2025 入库（2026-05-01 实施）
  U3 真实  2026-11-06 安全生产法修改决定（只改第八条第一款）
  U4 假设  硫化氢报警值由 7 ppm 调整为 5 ppm
  U5 假设  由清淤事故教训新增一条企业自查项（只对清淤作业适用）
  U6 假设  人工纠错：把“作业中每 15 分钟记录”的等级由整改项改为否决项
  U7 假设  5.2.1 预告将于 2027-07-01 被替代（只调整有效期）
每次更新后记录：受影响结论数 / 结论总数（重算比例）、结论发生变化的条数、选择性重算后与全量重算是否完全一致、两种做法的耗时。
对照：全量重算（重算比例 100%）；按文件失效（凡是被改文件下的结论全部重算）。
用法：python -m eval.e4_evolution
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import yaml

from shenru.assets.normparse import normalize_pdf_text, parse_gb, parse_statute
from shenru.evolve.amend import amendment_ops, parse_decision
from shenru.evolve.impact import apply_change_set, full_recheck, impact, new_change_set, reevaluate, verify_against_full
from shenru.onto.load import ingest_norm, load_obligations
from shenru.onto.schema import install_vocab
from shenru.reason.check import check_job
from shenru.store import Store

from .e3_defects import make_case, sample_cases

ROOT = Path(__file__).resolve().parents[1]
SEED = ROOT / "data/seed"
DATES = ["2023-06-03", "2025-06-03", "2026-06-03", "2026-12-03"]


def _add_doc(store: Store, v: int, doc_id: str) -> None:
    d = next(x for x in yaml.safe_load((SEED / "documents.yaml").read_text(encoding="utf-8"))["documents"] if x["id"] == doc_id)
    text = (SEED / d["text"].split(":", 1)[1]).read_text(encoding="utf-8-sig")
    clauses = parse_gb(normalize_pdf_text(text, running_head=d.get("running_head")), doc_id) if d["parser"] == "gb" else parse_statute(text, doc_id)
    ingest_norm(store, v, doc_id, d["title"], clauses, kind=d["kind"], effective_from=d.get("effective_from"),
                effective_to=d.get("effective_to"), status=d.get("status", "现行"), doc_no=d.get("doc_no"))
    n = store.get_node(f"DOC.{doc_id}")
    n.props = n.props | {"scope_industries": d.get("scope_industries"), "family": d.get("family"), "aliases": d.get("aliases", [])}
    store.upsert_node(n, v)
    if d.get("obligations"):
        load_obligations(store, v, SEED / d["obligations"])


def _shift_dates(facts: dict[str, Any], date: str) -> None:
    """把整份材料平移到另一天（所有 2026-06-03 的时间戳换成目标日期；培训、校准、演练日期同步平移）。"""
    delta_days = (time.mktime(time.strptime(date, "%Y-%m-%d")) - time.mktime(time.strptime("2026-06-03", "%Y-%m-%d"))) / 86400

    def walk(x: Any) -> Any:
        if isinstance(x, dict):
            return {k: walk(v) for k, v in x.items()}
        if isinstance(x, list):
            return [walk(v) for v in x]
        if isinstance(x, str) and len(x) >= 10 and x[:4].isdigit() and x[4] == "-" and x[7] == "-":
            t = time.mktime(time.strptime(x[:10], "%Y-%m-%d")) + delta_days * 86400 + 43200
            return time.strftime("%Y-%m-%d", time.localtime(t)) + x[10:]
        return x
    shifted = walk(facts)
    facts.clear()
    facts.update(shifted)


def run() -> dict[str, Any]:
    store = Store()
    v = store.new_version("e4", "基础：词表 + 安全生产法（2021）")
    install_vocab(store, v, str(SEED / "ontology.yaml"))
    _add_doc(store, v, "WSL-2021")
    store.db.commit()
    cases = sample_cases(60)
    for i, c in enumerate(cases):
        facts, _ = make_case(c["defects"])
        _shift_dates(facts, DATES[i % len(DATES)])
        store.put_job(c["id"], "permit_check", c["id"], {}, facts)
    store.db.commit()
    for c in cases:
        check_job(store, c["id"])

    def by_doc_invalidation(imp: dict[str, Any]) -> int:
        touched_docs = {x.split("#")[0].removeprefix("OB.").rsplit(".", 0)[0] for k in ("nodes_added", "nodes_modified", "nodes_removed")
                        for x in imp["diff"][k]}
        docs = {d.removeprefix("DOC.").removeprefix("TH.").split(".")[0] if d.startswith(("DOC.", "TH.")) else d.split("#")[0]
                for d in touched_docs}
        docs |= {x.split(".")[1] for k in ("nodes_added", "nodes_modified", "nodes_removed") for x in imp["diff"][k] if x.startswith(("OB.", "TH."))}
        return sum(1 for c in store.conclusions() if c["subject"] != "DECISION" and any(c["subject"].startswith(f"OB.{d}.") for d in docs))

    events: list[dict[str, Any]] = []

    def record(name: str, real: bool, v0: int, v1: int) -> None:
        t0 = time.perf_counter()
        imp = impact(store, v0, v1)
        rep = reevaluate(store, imp)
        t_sel = time.perf_counter() - t0
        t0 = time.perf_counter()
        full_recheck(store)
        t_full = time.perf_counter() - t0
        ver = verify_against_full(store)
        total = sum(1 for c in store.conclusions() if c["subject"] != "DECISION")
        events.append({
            "event": name, "real": real, "kg_version": f"{v0}→{v1}",
            "conclusions_total_after": total, "recomputed": rep["recomputed"] + len(imp.get("not_applicable_new", [])),
            "evidence_checks": rep["recomputed"], "spared_by_validity": len(imp["spared"]),
            "recompute_ratio": round((rep["recomputed"] + len(imp.get("not_applicable_new", []))) / total, 4) if total else 0.0,
            "doc_level_invalidation_would_recompute": by_doc_invalidation(imp),
            "changed": sum(1 for c in rep["changes"] if c["subject"] != "DECISION"),
            "decisions_changed": sum(1 for c in rep["changes"] if c["subject"] == "DECISION"),
            "consistent_with_full": ver["consistent"], "mismatches": len(ver["mismatches"]),
            "seconds_selective": round(t_sel, 3), "seconds_full": round(t_full, 3),
        })

    v0 = store.current_version()
    v1 = store.new_version("e4", "U1 13 号令入库")
    _add_doc(store, v1, "MEM13-2023"); store.db.commit()
    record("U1 13 号令入库（2024-01-01 施行）", True, v0, v1)

    v0 = v1
    v1 = store.new_version("e4", "U2 GB 46768 入库")
    _add_doc(store, v1, "GB46768-2025"); store.db.commit()
    record("U2 GB 46768—2025 入库（2026-05-01 实施）", True, v0, v1)

    def via_change_set(name: str, real: bool, source: str, ops: list[dict[str, Any]]) -> None:
        a = store.current_version()
        b = apply_change_set(store, new_change_set(store, source, name, ops), "e4")
        record(name, real, a, b)

    dec = (SEED / "norms/NPCSC-20261106-amendment.md").read_text(encoding="utf-8-sig")
    ops, _ = amendment_ops(store, "WSL-2021", parse_decision(dec, "中华人民共和国安全生产法")["changes"], "2026-11-06")
    via_change_set("U3 安全生产法修改决定（2026-11-06，第八条第一款）", True, "全国人大常委会修改决定", ops)

    def node_op(node_id: str, **over: Any) -> dict[str, Any]:
        n = store.get_node(node_id)
        d = {"node_id": n.node_id, "type": n.type, "label": n.label, "props": dict(n.props), "valid_from": n.valid_from,
             "valid_to": n.valid_to, "status": n.status, "origin": n.origin, "confidence": n.confidence}
        if "props" in over:
            d["props"] = d["props"] | over.pop("props")
        d.update(over)
        return {"op": "upsert_node", "node": d}

    via_change_set("U4 硫化氢报警值 7 → 5 ppm（假设）", False, "假设的标准修改单",
                   [node_op("TH.GB46768-2025.gas_alarm_ppm.硫化氢", props={"value": 5})])
    via_change_set("U5 新增清淤作业自查项（假设，来自事故教训）", False, "事故教训", [{"op": "upsert_node", "node": {
        "node_id": "OB.GB46768-2025.X.sludge", "type": "Obligation", "label": "清淤作业应安排专人在池外持续监测硫化氢",
        "props": {"doc": "GB46768-2025", "clause": "6.2.3", "subject": "作业单位", "modality": "MUST", "phase": "作业中", "element": "气体检测",
                  "summary": "清淤作业应安排专人在池外持续监测硫化氢", "applies_when": "contains(job.activity, '清淤')",
                  "check": "monitor.dedicated == True", "claim": None, "verify": "document", "severity": "major", "kind": "lesson"},
        "valid_from": "2026-05-01", "status": "confirmed", "origin": "human"}}])
    via_change_set("U6 人工纠错：6.2.3 由整改项改为否决项（假设）", False, "会话反馈",
                   [node_op("OB.GB46768-2025.6.2.3", props={"severity": "blocking"})])
    via_change_set("U7 5.2.1 预告 2027-07-01 被替代（假设，只调有效期）", False, "标准换版预告",
                   [{"op": "set_validity", "node_id": "OB.GB46768-2025.5.2.1", "valid_to": "2027-07-01"}])
    return {"jobs": len(cases), "job_dates": DATES, "events": events}


def main() -> None:
    res = run()
    out = ROOT / "eval/results"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"e4-{time.strftime('%Y%m%d-%H%M%S')}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"作业 {res['jobs']} 个，日期 {res['job_dates']}")
    print(f"{'更新事件':<44}{'结论总数':>8}{'重算':>6}{'比例':>8}{'按文件失效':>10}{'结论变':>6}{'决策变':>6}{'与全量一致':>10}{'选择s':>8}{'全量s':>8}")
    for e in res["events"]:
        print(f"{e['event']:<44}{e['conclusions_total_after']:>8}{e['recomputed']:>6}{e['recompute_ratio']:>8.2%}"
              f"{e['doc_level_invalidation_would_recompute']:>10}{e['changed']:>6}{e['decisions_changed']:>6}"
              f"{str(e['consistent_with_full']):>10}{e['seconds_selective']:>8}{e['seconds_full']:>8}")


if __name__ == "__main__":
    main()
