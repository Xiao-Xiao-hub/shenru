"""在 Mac 对隔离题库检索；输出候选去向，不输出评测题文本。"""

import argparse
import json
import re

import yaml

from shenru.embed import VectorIndex
from shenru.store import Store

from .common import PILOT, ROOT, rows, save
from .dedup import Literal, corpus, norm, vectors
from .v1_sources import OUT, get, put

THRESHOLD = 0.75
# 上次逐条结论中明确点名近题的条目，加上初审否决两题。仅用于校准，不作新排除名单。
NEAR_AUDIT = {49, 179, 167, 9, 175, 19, 97, 70, 76, 133, 150}


def calibration():
    manual = NEAR_AUDIT | {
        int(x[2:]) for x in json.loads((PILOT / "audit_veto.json").read_text()).values()
    }
    old = rows("dedup")
    assert len(old) == 90
    result = {}
    for threshold in (
        0.75,
        0.76,
        0.77,
        0.78,
        0.79,
        0.80,
        0.81,
        0.82,
        0.83,
        0.84,
        0.85,
        0.90,
    ):
        hits = {int(r["id"][2:]) for r in old if r["cosine"] > threshold}
        result[str(threshold)] = {"删": len(hits), "覆盖人工近题": len(hits & manual)}
    save(
        OUT / "threshold.json",
        {"旧候选": 90, "人工近题": sorted(manual), "各线": result, "选用": THRESHOLD},
    )


def gas_limits(t, gases):
    if not re.search(r"报警|报.{0,2}警|设定值|ppm|mg[/／]m|换算", t, re.IGNORECASE):
        return set()
    return set(re.findall("|".join(map(re.escape, gases)), t))


def run(start, stop, model=None):
    refs = list(corpus())
    texts = [x[2] for x in refs]
    literal = Literal(texts)
    gases = sorted(
        yaml.safe_load((ROOT / "data/seed/obligations.gb46768.yaml").read_text())[
            "tables"
        ]["gas_alarm_mgm3"],
        key=len,
        reverse=True,
    )
    excluded = set().union(*(gas_limits(t, gases) for t in texts))
    seen = set()
    for i in range(1, start):
        r = get("dedup", f"V1{i:05}")
        seen.add(r["normalized"])
    model = model or VectorIndex(Store()).model
    refmat = vectors(model, texts)
    ids = [f"V1{i:05}" for i in range(start, stop + 1)]
    questions = [get("question", x)["question"] for x in ids]
    matrix = vectors(model, questions) @ refmat.T
    for item, q, sims in zip(ids, questions, matrix, strict=True):
        reason, index = literal.match(q)
        nearest = int(sims.argmax())
        sim = float(sims[nearest])
        nq = norm(q)
        if not reason:
            if not nq or len(q) > 200:
                reason = "空题或题干过长"
            elif sim > 0.9:
                reason = "余弦超过0.9"
            elif sim > THRESHOLD:
                reason = f"余弦超过{THRESHOLD}"
            elif gas_limits(q, gases) & excluded:
                reason = "同物质报警限值"
            elif nq in seen:
                reason = "批内相同问题"
        seen.add(nq)
        put(
            "dedup",
            {
                "id": item,
                "normalized": nq,
                "reason": reason,
                "cosine": sim,
                "nearest": refs[nearest][:2],
                "literal_match": refs[index][:2] if index is not None else None,
            },
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--start", type=int, default=1)
    p.add_argument("--stop", type=int, default=120)
    a = p.parse_args()
    calibration()
    run(a.start, a.stop)
