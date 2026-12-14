"""E2 事故调查报告结构化评测：系统抽取结果对照人工金标。

金标：`data/eval/e2_gold.jsonl`（40 份报告，逐份阅读标注；格式见 `data/eval/e2_标注说明.md`）。
比较的系统配置：
  - 本方法的规则部分：先按章节结构定位“原因 / 存在问题 / 责任认定”部分，再按调查报告用语规则逐句判管理环节；
  - 不看章节结构：全文所有段落都判；
  - 直接用规范条文的关键词：不用调查报告用语规则（看“规范用语”和“调查报告用语”的差距）；
  - 可选 --candidates 文件：流水线（规则 + 本地小模型 + 人工确认）给出的每份报告的认定与环节，同口径比较。
指标：
  - 管理环节（报告一级）：系统给出的失效环节集合对照金标 elements_failed，微平均 P/R/F1；
  - 调查认定（认定一级）：金标中针对企业和人员的认定，被系统某段覆盖的比例（找到率）；
  - 环节判断：把金标认定的原文直接交给系统判环节，环节集合的 P/R/F1 与完全一致率（把“找没找到”和“判得对不对”分开看）；
  - 属性：空间类型、气体、盲目施救；
  - 条款引用：金标逐条引用经引用解析落到图谱条款后，系统是否也解析到同一条（查全）；
  - 事故经过定位：金标首尾标记是否都落在系统判为“事故经过”的段落里。
规则是对着 eval/e2_dev_ids.txt 里的 14 份调的，结果按“开发集 / 测试集”分开报告，对外只引用测试集的数字。
用法：python -m eval.e2_incidents [--gold data/eval/e2_gold.jsonl] [--raw data/raw] [--candidates x.jsonl] [--out eval/results]
"""
from __future__ import annotations

import argparse
import json
import re
import time
from collections import Counter
from pathlib import Path
from typing import Any

from shenru.assets.citation import resolve
from shenru.build import build
from shenru.onto.incidents import extract, read_reports, sectionize
from shenru.onto.schema import tag_elements, tag_findings
from shenru.reason.violation import article_of
from shenru.store import Store

ROOT = Path(__file__).resolve().parents[1]
_WS = re.compile(r"\s+")


def norm(s: str) -> str:
    return _WS.sub("", s or "")


class PRF:
    """集合对集合的微平均查准 / 查全。"""

    def __init__(self) -> None:
        self.tp = self.fp = self.fn = 0

    def add(self, pred: set[str], gold: set[str]) -> None:
        self.tp += len(pred & gold)
        self.fp += len(pred - gold)
        self.fn += len(gold - pred)

    def result(self) -> dict[str, float]:
        p = self.tp / (self.tp + self.fp) if self.tp + self.fp else 0.0
        r = self.tp / (self.tp + self.fn) if self.tp + self.fn else 0.0
        return {"P": round(p, 3), "R": round(r, 3), "F1": round(2 * p * r / (p + r), 3) if p + r else 0.0,
                "tp": self.tp, "fp": self.fp, "fn": self.fn}


def covers(para: str, quote: str) -> bool:
    """系统的一段是否覆盖了金标的一句原文：原文被包含，或两者最长公共片段占原文六成以上。"""
    p, q = norm(para), norm(quote)
    if not q or not p:
        return False
    if q in p or p in q:
        return True
    # 金标可能跨了系统的两段：按句切开，过半的句子落在这一段里也算
    parts = [x for x in re.split(r"[。；;]", q) if len(x) >= 8]
    return bool(parts) and sum(x in p for x in parts) / len(parts) >= 0.6


def _keyword_tags(text: str) -> list[str]:
    tags = tag_elements(text)
    top = max(tags.values(), default=0)
    return sorted(e for e, c in tags.items() if c == top or c >= 2)[:3]


def system(row: dict[str, Any], text: str, *, structure: bool = True, cues: bool = True) -> dict[str, Any]:
    """structure=False：不看章节，全文逐段判；cues=False：不用调查报告用语规则，直接用规范条文的关键词。"""
    ex = extract(row, text, use_manifest=False)      # 只用报告正文，不用采集时登记的字段
    classify = (lambda t: sorted(tag_findings(t))) if cues else _keyword_tags
    if structure and cues:
        findings = [{"text": f["text"], "elements": f["elements"]} for f in ex["findings"]]
    else:
        paras = ex["paras"] if not structure else [p for p in ex["paras"] if p["role"] in ("cause", "problems")]
        findings = [{"text": p["text"], "elements": classify(p["text"])} for p in paras if len(p["text"]) >= 12]
        findings = [f for f in findings if f["elements"]]
    return {"findings": findings, "classify": classify, "space_type": ex["space_type"], "gas": ex["gas"],
            "blind_rescue": ex["blind_rescue"], "paras": ex["paras"],
            "cite_text": ex["cite_text"] if structure else "\n".join(p["text"] for p in ex["paras"])}


def evaluate(gold: list[dict[str, Any]], systems: dict[str, dict[str, Any]], store: Store) -> dict[str, Any]:
    rep, fnd, gas, cite = PRF(), PRF(), PRF(), PRF()
    found = total = exact = 0
    space_ok = space_n = blind_ok = blind_n = narr_ok = narr_n = 0
    cite_out_of_graph = n_cls = 0
    miss_by_element: Counter[str] = Counter()
    extra_by_element: Counter[str] = Counter()
    per_report = []
    for g in gold:
        s = systems.get(g["id"])
        if s is None:
            continue
        gold_set = set(g.get("elements_failed") or [])
        pred_set = {e for f in s["findings"] for e in f["elements"]}
        rep.add(pred_set, gold_set)
        miss_by_element.update(gold_set - pred_set)
        extra_by_element.update(pred_set - gold_set)
        n_found = 0
        for gf in g["findings"]:
            if not gf.get("elements"):
                continue            # 监管部门的问题、没有落到管理环节的认定不计入
            total += 1
            hit = [f for f in s["findings"] if covers(f["text"], gf["quote"])]
            if not hit:
                continue
            found += 1
            n_found += 1
        for gf in g["findings"]:
            if gf.get("elements") and s.get("classify"):
                pe = set(s["classify"](gf["quote"]))
                fnd.add(pe, set(gf["elements"]))
                exact += pe == set(gf["elements"])
                n_cls += 1
        at = g["attributes"]
        if at.get("space_type") and at["space_type"] != "其他":
            space_n += 1
            space_ok += s["space_type"] == at["space_type"]
        if at.get("blind_rescue") is not None:
            blind_n += 1
            blind_ok += bool(s["blind_rescue"]) == bool(at["blind_rescue"])
        gas.add({x.replace("沼气", "甲烷") for x in s["gas"]},
                {re.sub(r"[（(].*", "", x).replace("沼气", "甲烷") for x in at.get("gas") or []})
        date = at.get("incident_date")
        gold_cites: set[str] = set()
        for gf in g["findings"]:
            for c in gf.get("citations") or []:
                rs = [r for r in resolve(f"《{c['law']}》{c['article']}", store, date) if r.node_id]
                if rs:
                    gold_cites.update(article_of(r.node_id) for r in rs)
                else:
                    cite_out_of_graph += 1
        if gold_cites:
            pred_cites = {article_of(r.node_id) for r in resolve(s["cite_text"], store, date) if r.node_id}
            cite.add(pred_cites & gold_cites, gold_cites)   # 系统会多收责任认定部分的其他引用，这里只看查全
        nm = g.get("narrative") or {}
        if nm.get("start_marker") and nm.get("end_marker"):
            narr_n += 1
            narr = norm(" ".join(p["text"] for p in s["paras"] if p["role"] == "narrative"))
            narr_ok += norm(nm["start_marker"])[:20] in narr and norm(nm["end_marker"])[-20:] in narr
        per_report.append({"id": g["id"], "gold": sorted(gold_set), "pred": sorted(pred_set),
                           "findings_gold": sum(bool(f.get("elements")) for f in g["findings"]), "findings_found": n_found})
    return {
        "n_reports": len(per_report),
        "环节（报告一级）": rep.result(),
        "认定找到率": {"found": found, "total": total, "rate": round(found / total, 3) if total else 0.0},
        "环节判断（给定金标认定原文）": fnd.result() | {"完全一致率": round(exact / n_cls, 3) if n_cls else 0.0, "n": n_cls},
        "空间类型正确率": {"ok": space_ok, "n": space_n, "rate": round(space_ok / space_n, 3) if space_n else 0.0},
        "气体": gas.result(),
        "盲目施救判断正确率": {"ok": blind_ok, "n": blind_n, "rate": round(blind_ok / blind_n, 3) if blind_n else 0.0},
        "条款引用查全（图谱内）": {"found": cite.tp, "total": cite.tp + cite.fn, "rate": cite.result()["R"],
                          "金标引用中图谱未收录的条数": cite_out_of_graph},
        "事故经过定位正确率": {"ok": narr_ok, "n": narr_n, "rate": round(narr_ok / narr_n, 3) if narr_n else 0.0},
        "漏判最多的环节": miss_by_element.most_common(6), "多判最多的环节": extra_by_element.most_common(6),
        "per_report": per_report,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gold", default=str(ROOT / "data/eval/e2_gold.jsonl"))
    ap.add_argument("--raw", default=str(ROOT / "data/raw"))
    ap.add_argument("--candidates", help="流水线输出（每行 {id, findings:[{text, elements}], ...}），与规则结果同口径比较")
    ap.add_argument("--out", default=str(ROOT / "eval/results"))
    a = ap.parse_args()
    gold = [json.loads(ln) for ln in Path(a.gold).read_text(encoding="utf-8-sig").splitlines() if ln.strip()]
    rows, texts = read_reports(Path(a.raw) / "reports")
    by_id = {r["id"]: r for r in rows}
    store = Store()
    build(store, ROOT / "data/seed", Path(a.raw))
    ids = [g["id"] for g in gold if g["id"] in texts]
    configs: dict[str, dict[str, Any]] = {
        "本方法的规则部分（章节结构 + 调查报告用语规则）": {i: system(by_id[i], texts[i]) for i in ids},
        "不看章节结构（全文逐段判）": {i: system(by_id[i], texts[i], structure=False) for i in ids},
        "直接用规范条文的关键词（不用调查报告用语规则）": {i: system(by_id[i], texts[i], cues=False) for i in ids},
    }
    if a.candidates:
        base = next(iter(configs.values()))
        cand = {}
        for ln in Path(a.candidates).read_text(encoding="utf-8-sig").splitlines():
            if ln.strip():
                c = json.loads(ln)
                if c["id"] in base:
                    cand[c["id"]] = base[c["id"]] | {"classify": None} | {k: c[k] for k in ("findings", "space_type", "gas", "blind_rescue") if k in c}
        configs[f"流水线输出（{Path(a.candidates).name}）"] = cand
    dev = {x.strip() for x in (ROOT / "eval/e2_dev_ids.txt").read_text(encoding="utf-8").splitlines() if x.strip() and not x.startswith("#")}
    splits = {"测试集（调规则时没看过）": [g for g in gold if g["id"] not in dev], "开发集（调规则时看过）": [g for g in gold if g["id"] in dev]}
    results = {f"{name} · {sp}": evaluate(gs, sysm, store) for sp, gs in splits.items() if gs for name, sysm in configs.items()}
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    (out / f"e2-{stamp}.json").write_text(json.dumps({"gold": a.gold, "results": results}, ensure_ascii=False, indent=1), encoding="utf-8")
    for name, r in results.items():
        print(f"\n== {name}（{r['n_reports']} 份）")
        for k, v in r.items():
            if k not in ("per_report", "n_reports"):
                print(f"  {k}: {v}")


if __name__ == "__main__":
    main()
