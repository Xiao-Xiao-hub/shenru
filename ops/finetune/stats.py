"""汇总实测 usage、校准候选、筛选去向和分词长度。零成品时预算留空。"""

import argparse
import json
import sqlite3
from collections import Counter

import numpy as np

from .common import PILOT, WORK, dump, rows, save
from .convert import lines
from .screen import checks


def read(path):
    return [json.loads(s) for s in path.read_text().splitlines() if s]


def lengths(values):
    if not values:
        return {"行数": 0}
    return {
        "行数": len(values),
        "最短": min(values),
        "中位数": float(np.median(values)),
        "P95": float(np.percentile(values, 95)),
        "最长": max(values),
        "超过4k比例": sum(v > 4096 for v in values) / len(values),
        "超过8k比例": sum(v > 8192 for v in values) / len(values),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    con = sqlite3.connect(WORK / "usage.sqlite")
    con.row_factory = sqlite3.Row
    ledger = [dict(r) for r in con.execute("SELECT * FROM usage ORDER BY id")]
    for r in ledger:
        if r["tokens"]:
            r["tokens"] = json.loads(r["tokens"])
    accepted = read(PILOT / "accepted.jsonl")
    by_id = {r["id"]: r for r in accepted}
    candidates = rows("questions")
    n = len(candidates)
    cost = sum(r["amount"] for r in ledger)
    secs = sum(r["seconds"] or 0 for r in ledger)
    bill = {}
    for q in candidates:
        group = [r for r in ledger if r["item"] == q["id"]]
        bill[q["id"]] = {
            "请求数": len(group),
            "输入": sum((r["tokens"] or {}).get("prompt_tokens", 0) for r in group),
            "输出": sum((r["tokens"] or {}).get("completion_tokens", 0) for r in group),
            "费用上界元": sum(r["amount"] for r in group),
            "单路接口秒": sum(r["seconds"] or 0 for r in group),
        }
    eligible = {r["id"] for r in rows("dedup") if not r["reason"]}
    processed = [r for r in rows("raft") if r["id"] in eligible]
    length_rows = read(PILOT / "lengths.jsonl")

    def shares(values):
        counts = Counter(values)
        return {
            k: {"题数": v, "比例": v / sum(counts.values())} for k, v in counts.items()
        }

    stats = {
        "候选题": n,
        "取回原始作答": sum(
            not r["reason"] and r["id"] in eligible for r in rows("traces")
        ),
        "加工题": len(processed),
        "候选题型": shares(r["kind"] for r in candidates),
        "加工题型": shares(r["kind"] for r in processed),
        "加工格式": shares(r["style"] for r in length_rows),
        "加工缺依据题": sum(r["missing"] for r in processed),
        "排重": json.loads((PILOT / "dedup.json").read_text())["results"],
        "仅待异模评审题": sum(
            r["reasons"] == ["待独立评审"] for r in read(PILOT / "screening.jsonl")
        ),
        "程序合格题": sum(not checks(r) for r in processed),
        "成品题": len(by_id),
        "成品对话行": len(accepted),
        "筛选通过率": len(by_id) / n if n else None,
        "成品题型": shares(r["kind"] for r in by_id.values()),
        "成品格式": shares(r["format"] for r in by_id.values()),
        "成品长度": lengths([r["tokens"] for r in accepted]),
        "加工候选长度": lengths(
            [v for r in read(PILOT / "lengths.jsonl") for v in r["tokens"]]
        ),
        "输入token": sum(x["输入"] for x in bill.values()),
        "输出token": sum(x["输出"] for x in bill.values()),
        "单路接口秒": secs,
        "累计费用上界元": cost,
        "每候选元": cost / n if n else None,
        "每成品元": cost / len(by_id) if by_id else None,
        "逐题费用": bill,
        "全量数据预算": [
            {
                "成品": k,
                "费用元": k * cost / len(by_id) if by_id else None,
                "单路接口小时": k * secs / 3600 / len(by_id) if by_id else None,
            }
            for k in (5000, 10000, 15000)
        ],
    }
    print(dump({k: v for k, v in stats.items() if k != "逐题费用"}))
    if not a.dry_run:
        save(PILOT / "stats.json", stats)
        lines(PILOT / "usage.jsonl", ledger)


if __name__ == "__main__":
    main()
