"""E5 辅助指标：依据包的依据覆盖率（不经过任何模型）。

问题原话直接交给 regulation_lookup，看标准答案的原文锚点（条一级）有没有出现在返回的依据包里；
对照是 kg_search 的前 8 条。这个数字是问答正确率的上限参考：依据没取到，模型答对只能靠记忆。
开发子集（题号序号能被 3 整除的 40 题）用于调整依据包的取法，其余 80 题只用于报告。

用法：python -m eval.e5_pack [--show-miss]
"""
from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path

from shenru.api import Service
from shenru.build import build
from shenru.store import Store

ROOT = Path(__file__).resolve().parents[1]


def article(anchor: str) -> str:
    """条一级：MEM13-2023#A21.P1.I1 → MEM13-2023#A21；GB46768-2025#5.9.1.c → GB46768-2025#5.9.1；案例锚点 → 案例编号。"""
    doc, _, loc = anchor.partition("#")
    if re.fullmatch(r"[PR]\d{4}", doc):
        return doc
    loc = loc.split("@")[0]
    m = re.match(r"A\d+", loc)
    if m:
        return f"{doc}#{m.group(0)}"
    loc = re.sub(r"\.[a-z](\.\d+)?$", "", loc)
    return f"{doc}#{loc}"


def anchors_in(obj) -> set[str]:
    text = json.dumps(obj, ensure_ascii=False)
    found = set(re.findall(r"[A-Za-z][A-Za-z0-9\-]*#[^\s\"“”，。；、）)（(【】]+", text))
    found |= {m for m in re.findall(r"(?:PC|INC)\.([PR]\d{4})", text)}
    return {article(a) for a in found}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--show-miss", action="store_true", help="只显示开发子集的未命中")
    ap.add_argument("--dev-only", action="store_true", help="仅运行开发子集，用于调参")
    ap.add_argument("--gold", type=Path, default=ROOT / "data/eval/e5_qa.jsonl", help="指定题库")
    ap.add_argument("--all-dev", action="store_true", help="指定题库的所有题都是开发题")
    ap.add_argument("--report-only", action="store_true", help="仅运行原题库报告子集，冻结后使用")
    ap.add_argument("--out", type=Path, help="指定结果文件，避免覆盖历史结果")
    ap.add_argument("--snapshot", type=Path, help="保存本次选中题的原始依据包")
    ap.add_argument("--raw", default=str(ROOT / "data/raw"))
    ap.add_argument("--embed", action="store_true", help="开启向量融合检索（需要 uv sync --extra embed）")
    a = ap.parse_args()
    if a.report_only and (a.dev_only or a.all_dev):
        ap.error("--report-only 不能与开发集选项同时使用")
    with a.gold.open(encoding="utf-8-sig") as src:
        lines = (ln for ln in src if ln.strip())
        qs = [(i, json.loads(ln)) for i, ln in enumerate(lines)
              if (not a.dev_only or a.all_dev or i % 3 == 0) and (not a.report_only or i % 3 != 0)]
    store = Store()
    build(store, ROOT / "data/seed", Path(a.raw))
    svc = Service(store)
    svc.today = "2026-11-17"
    if a.embed:
        from shenru.embed import VectorIndex
        svc.vectors = VectorIndex(store)
    agg = defaultdict(lambda: defaultdict(list))
    sizes = []
    checklist_stats = defaultdict(list)
    per_question = []
    snapshots = []
    for i, q in qs:
        gold = {article(x) for x in q["anchors"]}
        checklist_gold = gold.copy()
        if q["type"] == "case":       # 案例题答出任一相关真实案例即可，覆盖率按“是否给出了案例”算
            gold = set()
        pack = svc.regulation_lookup(q["question"], q.get("date"), q.get("industry"))
        pack_chars = len(json.dumps(pack, ensure_ascii=False))
        sizes.append(pack_chars)
        if a.snapshot:
            snapshots.append({"id": q["id"], "type": q["type"], "pack": pack})
        base = svc.kg_search(q["question"], q.get("date"))
        split = "开发" if a.all_dev or i % 3 == 0 else "报告"
        required = pack.get("作答要点", {}).get("必须写", [])
        # 句子里的【锚点】是唯一可可靠映射到标准答案的标识。
        required_anchors = anchors_in(required)
        for key in (split, "全部"):
            checklist_stats[key].append((len(checklist_gold & required_anchors), len(checklist_gold), len(required), sum(len(x) for x in required)))
        for name, got in (("依据包", anchors_in(pack)), ("kg_search前8", anchors_in(base))):
            if q["type"] == "case":
                hit_any = hit_all = bool(pack.get("相关案例")) if name == "依据包" else bool(base.get("相关案例"))
            else:
                hit_any, hit_all = bool(gold & got), gold <= got
            if name == "依据包":
                per_question.append({"id": q["id"], "type": q["type"], "split": split,
                                     "pack_hit_all": hit_all, "pack_hit_any": hit_any,
                                     "required_hit": len(checklist_gold & required_anchors), "total": len(checklist_gold),
                                     "required_count": len(required), "required_chars": sum(len(x) for x in required),
                                     "pack_chars": pack_chars})
            for key in (split, "全部", f"{split}/{q['type']}"):
                agg[name][key].append((hit_any, hit_all))
            if a.show_miss and split == "开发" and name == "依据包" and not hit_all:
                print(f"  未全中 {q['id']} [{q['type']}] {q['question'][:50]} 缺 {sorted(gold - got)}")
    out = {}
    for name, d in agg.items():
        out[name] = {k: {"n": len(v), "至少命中一条": round(sum(x for x, _ in v) / len(v), 3), "全部命中": round(sum(y for _, y in v) / len(v), 3)}
                     for k, v in sorted(d.items())}
    out["必须写清单"] = {}
    for key, rows in checklist_stats.items():
        matched, total = sum(r[0] for r in rows), sum(r[1] for r in rows)
        eligible = [r for r in rows if r[1]]
        out["必须写清单"][key] = {
            "题数": len(rows), "有标准锚点题数": len(eligible),
            "标准锚点覆盖率": round(matched / total, 3) if total else None,
            "至少命中一条": round(sum(r[0] > 0 for r in eligible) / len(eligible), 3) if eligible else None,
            "全部命中": round(sum(r[0] == r[1] for r in eligible) / len(eligible), 3) if eligible else None,
            "平均条数": round(sum(r[2] for r in rows) / len(rows), 2),
            "平均字数": round(sum(r[3] for r in rows) / len(rows), 2),
        }
    out["逐题"] = per_question
    if a.snapshot:
        a.snapshot.write_text(json.dumps(snapshots, ensure_ascii=False, indent=1), encoding="utf-8")
    out["依据包平均字数"] = round(sum(sizes) / len(sizes))
    out["依据包最大字数"] = max(sizes)
    (a.out or ROOT / "eval/results" / ("e5-pack-embed.json" if a.embed else "e5-pack.json")).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    for name in ("依据包", "kg_search前8"):
        for k in ("开发", "报告", "全部"):
            if k in out[name]:
                print(name, k, out[name][k])
    for k in ("开发", "报告", "全部"):
        if k in out["必须写清单"]:
            print("必须写清单", k, out["必须写清单"][k])
    print("字数", out["依据包平均字数"], out["依据包最大字数"])


if __name__ == "__main__":
    main()
