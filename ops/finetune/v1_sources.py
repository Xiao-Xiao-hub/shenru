"""第二阶段取材。在独立的合成图谱中排除留出个案，均衡轮转题材。"""

import argparse
import json
import random
import re
import sqlite3
from collections import Counter, defaultdict

from shenru.store import Store

from .common import PILOT, ROOT, save
from .sources import TYPES

V1 = ROOT / "dist/finetune-v1"
OUT = ROOT / "data/finetune/v1"
GRAPH = V1 / "synthesis.db"
SEED = 20261124


def checkpoint(stage, item):
    # 841 号起采用新的取材配方，旧未出题的排程保留在 source。
    if stage == "source" and int(item[2:]) > 840:
        stage = "source_full"
    return V1 / stage / (item + ".json")


def get(stage, item):
    return json.loads(checkpoint(stage, item).read_text())


def put(stage, row):
    save(checkpoint(stage, row["id"]), row)
    return row


def prepare_graph():
    manifest = json.loads((PILOT / "holdout.json").read_text())
    excluded = sorted(x for v in manifest["excluded"].values() for x in v)
    V1.mkdir(parents=True, exist_ok=True)
    if not GRAPH.exists():
        tmp = GRAPH.with_suffix(".building")
        with (
            sqlite3.connect(ROOT / "data/shenru.db") as src,
            sqlite3.connect(tmp) as db,
        ):
            src.backup(db)
            assets = [
                ("PEN-" if x.startswith("PC.") else "RPT-") + x.split(".")[1]
                for x in excluded
            ]
            nodes = set(excluded)
            for x in excluded:
                nodes.update(
                    r[0]
                    for r in db.execute(
                        "select dst from edges where src=? and rel='has_finding'", (x,)
                    )
                )
            for name in nodes:
                db.execute("delete from edges where src=? or dst=?", (name, name))
                db.execute("delete from provenance where owner_id=?", (name,))
                db.execute("delete from vectors where node_id=?", (name,))
                db.execute("delete from nodes where node_id=?", (name,))
            for name in assets:
                db.execute(
                    "delete from provenance where anchor_id in (select anchor_id from anchors where asset_id=?)",
                    (name,),
                )
                db.execute("delete from anchors where asset_id=?", (name,))
                db.execute("delete from assets where asset_id=?", (name,))
        tmp.rename(GRAPH)
    s = Store(GRAPH)
    assert s.current_version() == manifest["graph_version"]
    for kind, ids in manifest["excluded"].items():
        assert len(s.nodes(kind)) == manifest["counts"][kind] - len(ids)
        for x in ids:
            assert s.get_node(x) is None
            prefix = ("PEN-" if x.startswith("PC.") else "RPT-") + x.split(".")[1]
            assert not s.get_asset(prefix)
            assert not s.db.execute(
                "select 1 from anchors where asset_id=?", (prefix,)
            ).fetchone()
    save(
        OUT / "holdout.json",
        manifest
        | {
            "合成库处罚": len(s.nodes("PenaltyCase")),
            "合成库事故": len(s.nodes("Incident")),
        },
    )
    return s


def pools(s):
    normative = []
    texts = set()
    groups = defaultdict(list)
    for n in s.nodes("Clause"):
        t = n.props["text"]
        if (
            n.valid_to
            or n.props["kind"] not in {"clause", "article", "para", "item"}
            or not 24 <= len(t) <= 650
            or t in texts
        ):
            continue
        if not re.search("应|不得|可以|必须|负责|由|罚|禁止|采取|方可", t):
            continue
        texts.add(t)
        entry = (n.node_id,)
        normative.append(entry)
        prefix, npart = n.node_id.split("#", 1)
        if "." in npart:
            groups[(prefix, npart.rsplit(".", 1)[0])].append(n.node_id)
    cases = [(n.node_id,) for typ in ("PenaltyCase", "Incident") for n in s.nodes(typ)]
    pairs = []
    for group in groups.values():
        pairs.extend((a, b) for i, a in enumerate(group) for b in group[i + 1 : i + 4])
    obligations = []
    for n in s.nodes("Obligation"):
        p = n.props
        if not p.get("clause"):
            continue
        cl = p["doc"] + "#" + p["clause"]
        if not s.get_node(cl):
            continue
        obligations.append((n.node_id, cl))
        if p.get("penalty"):
            pen = p["doc"] + "#" + p["penalty"]
            if s.get_node(pen):
                pairs.append((cl, pen))
    thresholds = [(n.node_id,) for n in s.nodes("Threshold")]
    fines = [
        x
        for x in normative
        if re.search("罚款|吊销|没收|停产停业|拘留", s.get_node(x[0]).props["text"])
    ]
    return {
        "条款或数值": normative + obligations + thresholds,
        "罚则": fines,
        "案例或事故": cases,
        "无答案或越界": normative,
        "多跳": list(dict.fromkeys(pairs)),
    }


def build(n):
    s = prepare_graph()
    materials = pools(s)
    counts = Counter()
    rng = random.Random(SEED)
    caps = {
        "Threshold": 10,
        "PenaltyCase": 14,
        "Incident": 14,
        "Obligation": 12,
        "Clause": 36,
    }
    queues = {k: [] for k in materials}
    for i in range(n):
        if i < 840:
            recipe = TYPES
            offset = i
        elif 5160 <= i < 5260:
            # 放量后按真实入选结果补足法规罚则，继续使用同一条款次数上限。
            recipe = ["罚则"]
            offset = i - 5160
        else:
            # 根据已完成批次的罚则入选率依次调节，新的配方只用于尚未出题的材料。
            if i < 1640:
                clause_slots, fine_slots, case_slots, multi_slots = 32, 25, 19, 18
            elif i < 3740:
                clause_slots, fine_slots, case_slots, multi_slots = 32, 20, 24, 18
            else:
                clause_slots, fine_slots, case_slots, multi_slots = 25, 30, 24, 15
            recipe = (
                ["条款或数值"] * clause_slots
                + ["罚则"] * fine_slots
                + ["案例或事故"] * case_slots
                + ["多跳"] * multi_slots
                + ["无答案或越界"] * 6
            )
            offset = i - (5260 if i >= 5260 else 840)
        if not offset % len(recipe):
            kinds = recipe.copy()
            rng.shuffle(kinds)
        kind = kinds[offset % len(recipe)]
        while True:
            if not queues[kind]:
                qs = [
                    g
                    for g in materials[kind]
                    if all(counts[x] < caps[s.get_node(x).type] for x in g)
                ]
                if not qs:
                    raise ValueError("题材上限已用完：" + kind)
                rng.shuffle(qs)
                queues[kind] = qs
            ids = queues[kind].pop()
            if all(counts[x] < caps[s.get_node(x).type] for x in ids):
                break
        counts.update(ids)
        item = f"V1{i + 1:05}"
        if checkpoint("source", item).exists():
            prior = get("source", item)
            if prior["kind"] == kind and tuple(prior["source_ids"]) == ids:
                continue
            if checkpoint("question", item).exists() or i < 1640:
                raise ValueError("已使用的材料排程发生变化：" + item)
            # 只调整尚未出题的计划，历史分配仍可复核。
            put(
                "source_plan_before_tuning"
                if i < 3740
                else "source_plan_before_final_adjustment",
                prior,
            )
        material = []
        for x in ids:
            node = s.get_node(x)
            if node.type == "Clause":
                evidence = {"标题": node.label, "原文": node.props["text"]}
            elif node.type in ("PenaltyCase", "Incident"):
                evidence = {
                    "标题": node.label,
                    **{
                        k: v
                        for k, v in node.props.items()
                        if v not in (None, [], {}) and k not in ("unresolved",)
                    },
                }
            else:
                evidence = {"名称": node.label, **node.props}
            material.append(evidence)
        put(
            "source",
            {
                "id": item,
                "index": i,
                "kind": kind,
                "source_ids": ids,
                "material": material,
                "turn": max(counts[x] for x in ids),
            },
        )
    s.close()
    return counts


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--limit", type=int, default=120)
    a = p.parse_args()
    print("累计分配次数与不同节点数", sum((v := build(a.limit)).values()), len(v))
