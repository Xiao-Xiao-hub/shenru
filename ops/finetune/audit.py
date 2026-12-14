"""固定种子抽候选或成品，离线重放每次检索，生成供逐条阅读的对照。"""

import argparse
import json
import random
import re

from .common import PILOT, WORK, dump, rows, sha
from .convert import lines
from .dedup import corpus
from .trace import graph


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--pool", choices=["accepted", "candidate"], default="accepted")
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument(
        "--replay-sample", action="store_true", help="按抽查时冻结的母体和随机种子复核"
    )
    a = ap.parse_args()
    if a.pool == "accepted":
        ids = {
            json.loads(l)["id"]
            for l in (PILOT / "accepted.jsonl").read_text().splitlines()
            if l
        }
    else:
        ids = {r["id"] for r in rows("dedup") if not r["reason"]}
    if a.replay_sample:
        ids = set(json.loads((PILOT / "audit_sample.json").read_text())["pool"])
    pool = [r for r in rows("raft") if r["id"] in ids]
    sample = random.Random(20261123).sample(pool, min(a.n, len(pool)))
    print("抽样母体、实际抽样", len(pool), len(sample), flush=True)
    if not sample or a.dry_run:
        return
    svc = graph()
    frozen = {(p, i): q for p, i, q in corpus()}
    out = []
    for r in sample:
        trace = json.loads((WORK / "traces" / (r["id"] + ".json")).read_text())
        replay = []
        for c in (
            trace["calls"]
            + r["noise"]
            + [v for v in r["views"] if v["call_id"] == "second_cite"]
        ):
            if "anchor" in c:
                result = svc.cite(c["anchor"])
            else:
                result = getattr(svc, c["name"])(**c["args"])
            replay.append(sha(dump(result)) == c["sha256"] and result == c["result"])
        required = [
            s
            for v in r["views"]
            for s in v["result"].get("作答要点", {}).get("必须写", [])
        ]
        rest = r["answer"]
        for text in sorted(required, key=len, reverse=True):
            rest = rest.replace(text, "").replace(re.sub("【[^】]+】", "", text), "")
        out.append(
            {
                "id": r["id"],
                "kind": r["kind"],
                "question": r["question"],
                "nearest": r["nearest"],
                "near_text": frozen[tuple(r["nearest"])],
                "cosine": r["cosine"],
                "missing": r["missing"],
                "replay": replay,
                "required": required,
                "answer": r["answer"],
                "remaining": rest.strip(),
                "observations": [v["result"] for v in r["views"]],
            }
        )
    # 内含评测近邻，只能在本地复核。永不交给老师，也不随训练数据打包。
    lines(WORK / ("audit-" + a.pool + "-local.jsonl"), out)


if __name__ == "__main__":
    main()
