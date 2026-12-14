"""按成品对话行随机抽样，离线重放原始工具，给逐条阅读保留对照。"""

import argparse
import random
from concurrent.futures import ThreadPoolExecutor

from shenru.embed import VectorIndex
from shenru.store import Store

from .common import dump, save, sha
from .convert import lines
from .v1_export import release_views
from .v1_sources import GRAPH, V1, get
from .v1_trace import service


def replay(r, index):
    svc = service(index)
    receipts = []
    for c in r["raw"] + r["noise"]:
        ans = getattr(svc, c["name"])(**c["args"])
        receipts.append(ans == c["result"] and sha(dump(ans)) == c["sha256"])
    r0 = r["views"][0]["result"]
    primary = next(
        c["result"] for c in r["raw"] if c["call_id"] == r["views"][0]["call_id"]
    )
    required = r0["作答要点"]["必须写"]
    view_matches = (
        all(x in primary.get("作答要点", {}).get("必须写", []) for x in required)
        and all(x in primary.get("相关案例", []) for x in r0.get("相关案例", []))
        and r0["其他检索结果"] == [r["noise"][0]["result"]]
    )
    view_matches &= all(c in r["raw"] for c in r["views"][1:])
    return {
        "id": r["id"],
        "part": r["part"],
        "kind": r["kind"],
        "missing": r["missing"],
        "question": r["question"],
        "source_ids": r["source_ids"],
        "cosine": get("dedup", r["id"])["cosine"],
        "format": r["format"],
        "plan": r["plan"],
        "answer": r["answer"],
        "observations": [c["result"] for c in r["views"]],
        "replay": receipts,
        "view_matches": view_matches,
    }


def draw(start, stop, n, seed, name):
    _, retained, excluded = release_views()
    pool = [
        r | {"part": i}
        for r in retained
        if r["id"] not in excluded
        if start <= int(r["id"][2:]) <= stop
        for i in range(len(r["tokens"]))
    ]
    if name in (".", "..") or "/" in name:
        raise ValueError("抽查批次名称无效")
    selected = random.Random(seed).sample(pool, n)
    save(
        V1 / (name + ".population.json"),
        {
            "seed": seed,
            "range": [start, stop],
            "rows": [[r["id"], r["part"]] for r in pool],
            "selected": [[r["id"], r["part"]] for r in selected],
        },
    )
    idx = VectorIndex(Store(GRAPH))
    idx._sync()
    with ThreadPoolExecutor(max_workers=4) as workers:
        results = list(workers.map(lambda r: replay(r, idx), selected))
    lines(V1 / (name + ".jsonl"), results)
    print(
        "母体、抽样、回放一致、加工视图一致",
        len(pool),
        len(results),
        sum(all(r["replay"]) for r in results),
        sum(r["view_matches"] for r in results),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--start", type=int, default=1)
    p.add_argument("--stop", type=int, default=99999)
    p.add_argument("--n", type=int, default=60)
    p.add_argument("--seed", type=int, default=20261125)
    p.add_argument("--name", default="audit-final-1")
    a = p.parse_args()
    draw(a.start, a.stop, a.n, a.seed, a.name)
