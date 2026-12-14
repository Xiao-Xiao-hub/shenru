"""校准合格后分批放量，依据逐题检查点恢复。费用上限在请求之前由同一事务账本执行。"""

import argparse
import json
import sqlite3
import time

from shenru.embed import VectorIndex
from shenru.store import Store

from . import v1_dedup, v1_grade, v1_questions, v1_trace
from .common import WORK, dump, save
from .v1_export import collect, release_views
from .v1_sources import GRAPH, OUT, V1, build
from .v1_sources import checkpoint as stage_file


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--start", type=int, help="默认从最后完整批次的下一题恢复")
    p.add_argument("--batch", type=int, default=160)
    p.add_argument("--target", type=int, default=2000)
    p.add_argument("--workers", type=int, choices=range(1, 13), default=12)
    p.add_argument("--max-id", type=int, default=7000)
    a = p.parse_args()
    audited = [
        json.loads(l)
        for l in (OUT / "audit-calibration-2.jsonl").read_text().splitlines()
    ]
    if sum(r["pass"] for r in audited) / len(audited) < 0.85:
        raise RuntimeError("校准抽查未达到85%")
    calibration = [r for r in collect() if 121 <= int(r["id"][2:]) <= 240]
    if len(calibration) / 120 <= 0.40:
        raise RuntimeError("第二批120道校准候选的合格题比例未超过40%")
    if a.batch < 1 or (a.start is not None and a.start < 1):
        p.error("批量和题目编号必须为正数")
    idx = VectorIndex(Store(GRAPH))
    idx._sync()
    checkpoint = V1 / "progress.json"
    start = (
        a.start
        if a.start is not None
        else (
            json.loads(checkpoint.read_text())["completed_through"] + 1
            if checkpoint.exists()
            else 241
        )
    )
    while start <= a.max_id:
        _, merged, excluded = release_views()
        eligible = [r for r in merged if r["id"] not in excluded]
        size = sum(len(r["tokens"]) for r in eligible)
        with sqlite3.connect(WORK / "usage.sqlite", timeout=60) as db:
            db.execute("delete from finalized")
            db.executemany(
                "insert into finalized values(?,?)",
                [(r["id"], len(r["tokens"])) for r in eligible],
            )
            spent = db.execute("select sum(amount) from usage").fetchone()[0]
        print(
            dump(
                {
                    "下一编号": start,
                    "已合格对话": size,
                    "累计元": round(spent, 6),
                    "时刻": time.strftime("%H:%M:%S"),
                }
            ),
            flush=True,
        )
        if size >= a.target:
            return
        stop = min(a.max_id, start + a.batch - 1)
        if not stage_file("source", f"V1{stop:05}").exists():
            build(stop)
        for func, args in [
            (v1_questions.run, (start, stop, a.workers)),
            (v1_dedup.run, (start, stop, idx.model)),
            (v1_trace.run, (start, stop, a.workers, idx)),
            (v1_grade.run, (start, stop, a.workers)),
        ]:
            print(func.__module__, start, stop, flush=True)
            for retry in range(3):
                try:
                    func(*args)
                    break
                except Exception as exc:
                    if retry == 2 or "预留边界" in str(exc) or "HTTP 402" in str(exc):
                        raise
                    print("从检查点恢复", type(exc).__name__, flush=True)
                    time.sleep(2**retry * 4)
        save(V1 / "progress.json", {"completed_through": stop})
        start = stop + 1


if __name__ == "__main__":
    main()
