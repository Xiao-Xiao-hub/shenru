"""汇总冻结成品、全量评审分母、历史基线和本次独立费用账。"""

import json
import sqlite3
from collections import Counter

import numpy as np

from .common import WORK, save
from .v2_grade import OUT, D, read


def rows(p):
    return [json.loads(l) for l in p.read_text().splitlines()]


def distribution(seq):
    return {
        k: round(float(np.percentile(seq, q)), 2)
        for k, q in (
            ("最小", 0),
            ("P25", 25),
            ("中位", 50),
            ("P90", 90),
            ("P95", 95),
            ("最大", 100),
        )
    } | {"均值": round(float(np.mean(seq)), 2)}


def main():
    prov = rows(OUT / "provenance.jsonl")
    accepted = [r for r in prov if r["part"] == "作答"]
    screening = rows(OUT / "screening.jsonl")
    review = {
        "总数": len(screening),
        "首次一致": sum(x["aligned"][0] for x in screening),
        "修订后最终一致": sum(x["aligned"][-1] for x in screening),
        "初次不一致": sum(not x["aligned"][0] for x in screening),
        "初次不一致修回": sum(
            not x["aligned"][0] and x["aligned"][-1] for x in screening
        ),
        "综合初次通过": sum(x["passed"] and len(x["aligned"]) == 1 for x in screening),
        "综合最终通过": sum(x["passed"] for x in screening),
    }
    parts = Counter()
    for r in prov:
        parts.update(r["parts"])
    v1 = {
        r["question"]: r
        for r in rows(OUT.parent / "v1/provenance.jsonl")
        if not r["missing"]
    }
    missing = {
        r["question"]: r
        for r in rows(OUT.parent / "v1/provenance.jsonl")
        if r["missing"]
    }
    # 第一轮撤据题与有据题没有配对成品。逐行映射实际 v1c 文件，规划随对应问题计数。
    baseline = {}
    for side in ("train", "val"):
        count = Counter()
        for row in rows(OUT.parent / ("v1c/" + side + ".swift.jsonl")):
            q = row["messages"][1]["content"]
            r = missing.get(q) or v1[q]
            count["对话"] += 1
            count[
                "无答案或越界"
                if r["kind"] == "无答案或越界"
                else "撤依据"
                if r["missing"]
                else "有据"
            ] += 1
            count["题型-" + r["kind"]] += 1
            count["格式-" + r["format"]] += 1
        baseline[side] = dict(count)
    with sqlite3.connect(WORK / "usage.sqlite") as db:
        budget = [
            {"阶段": a, "状态": b, "请求": c, "元": round(e, 8)}
            for a, b, c, e in db.execute(
                "select stage,state,count(*),sum(amount) from usage group by stage,state order by stage,state"
            )
        ]
        usages = [
            json.loads(t[0])
            for t in db.execute("select tokens from usage where tokens is not null")
        ]
        ht = sum(
            u.get(
                "prompt_cache_hit_tokens",
                u.get("prompt_tokens_details", {}).get("cached_tokens", 0),
            )
            for u in usages
        )
        spend = sum(x["元"] for x in budget)
        db.execute("delete from finalized where item like 'V2/%'")
        for r in prov:
            db.execute(
                "insert or replace into finalized values (?,?)",
                ("V2/" + r["id"] + "/" + r["part"], 1),
            )
    summary = read(OUT / "stats.json") | {
        "评审": review,
        "长度": distribution([r["tokens"] for r in prov]),
        "笔记字": distribution([r["note_chars"] for r in accepted]),
        "笔记token": distribution([r["note_tokens"] for r in accepted]),
        "分段token": dict(parts),
        "总token": sum(parts.values()),
        "监督token": sum(r["loss"] for r in prov),
        "笔记总token": sum(r["note_tokens"] for r in accepted),
        "v1c": baseline,
        "费用明细": budget,
        "费用元": round(spend, 8),
        "用量": {
            "输入命中": ht,
            "输入未命中": sum(u["prompt_tokens"] for u in usages) - ht,
            "输出": sum(u["completion_tokens"] for u in usages),
        },
        "已知非盲题注入": read(D / "注入检查.json"),
        "撤据恢复": read(D / "恢复记录.json"),
    }
    save(OUT / "stats.json", summary)


if __name__ == "__main__":
    main()
