"""只读取第一轮采集记录，在独立工作盘重建有据观察及成对撤依据观察。"""

import functools
import json
import operator
import shutil
from collections import Counter

from shenru.api import Service
from shenru.store import Store

from .common import ROOT, dump, save, sha
from .v1_trace import call
from .v2_grade import OLD, D, read


def restore(row, svc):
    original = row["raw"][-1]
    result = original["result"]
    ids = row["source_ids"]
    required = [
        p
        for p in result.get("作答要点", {}).get("必须写", [])
        if any(i in p for i in ids)
    ]
    obs = {
        "作答要点": {"必须写": required, "可以补充": []},
        "其他检索结果": [n["result"] for n in row["noise"]],
    }
    cites = []
    if row["kind"] == "案例或事故":
        cards = [c for c in result.get("相关案例", []) if c["编号"] in ids]
        if cards:
            obs["相关案例"] = cards
        if not cards and not required:
            return
    elif row["kind"] == "多跳" or not required:
        for anchor in ids:
            if "#" not in anchor:
                continue
            loc = (svc.store.get_anchor(anchor) or {}).get("locator", {}).get("label")
            if anchor in dump(result) or (loc and loc in row["question"]):
                cite = call(svc, "cite", {"anchor_id": anchor}, len(cites) + 2)
                if cite["result"].get("原文"):
                    cites.append(cite)
        if row["kind"] == "多跳" and len(cites) != 2:
            return
        if cites:
            obs["需补取原文"] = [c["args"]["anchor_id"] for c in cites]
        if not cites and not required:
            obs["作答要点"]["必须写"] = result.get("作答要点", {}).get("必须写", [])[:2]
            if not obs["作答要点"]["必须写"]:
                return
    return row | {
        "views": [original | {"result": obs}, *cites],
        "missing": False,
        "raw": [*row["raw"], *cites],
    }


def main():
    D.mkdir(parents=True, exist_ok=True)
    db = D / "synthesis.db"
    if not db.exists():
        shutil.copyfile(OLD / "synthesis.db", db)
    if not (D / "tokenizer").exists():
        shutil.copytree(OLD.parent / "finetune/tokenizer", D / "tokenizer")
    svc = Service(Store(db))
    bars = {
        x["id"] for x in read(ROOT / "data/finetune/v1c/exclusions.json")["排除的对话"]
    }
    bars.update(read(ROOT / "data/finetune/v1/audit_veto_ids.json"))
    usable = {
        x["id"]
        for x in map(
            json.loads,
            (ROOT / "data/finetune/v1/provenance.jsonl").read_text().splitlines(),
        )
    }
    withheld = []
    counts = Counter()
    reasons = []
    blocked = set(
        functools.reduce(
            operator.iadd,
            read(ROOT / "data/finetune/v1/holdout.json")["excluded"].values(),
            [],
        )
    )
    for p in sorted((OLD / "trace").glob("*.json"), key=lambda p: sha("v2/" + p.name)):
        row = read(p)
        k = row["id"]
        if row["reason"]:
            continue
        missing = row["missing"] and row["kind"] != "无答案或越界"
        if missing:
            counts["历史撤据"] += 1
        if k in bars:
            if missing:
                reasons.append([k, "历史隔离或人工否决"])
            continue
        if not missing and k not in usable:
            continue
        assert not (set(row["source_ids"]) & blocked)
        row.update(category="普通", origin=k, filter=read(OLD / "dedup" / p.name))
        if missing:
            recovered = restore(row, svc)
            if not recovered:
                reasons.append([k, "冻结回执未能定位可核实的原文"])
                continue
            withheld.append(row)
            row = recovered | {"category": "恢复依据"}
        if row["kind"] == "无答案或越界":
            row["category"] = "无答案或越界"
        save(D / "trace" / p.name, row)
        counts[row["category"]] += 1
    # 备用候选也必须经独立评审，发布时只保留两侧都通过的四十对。
    for row in withheld:
        item = row["id"] + "-withdrawn"
        save(D / "trace" / (item + ".json"), row | {"id": item, "category": "撤依据"})
    save(
        D / "恢复记录.json",
        {"计数": dict(counts), "撤据待选": len(withheld), "未恢复": reasons},
    )
    print(counts, len(withheld), flush=True)


if __name__ == "__main__":
    main()
