"""按固定随机种子从工作区图谱抽取题材，先留出案例与事故。"""

import random

from shenru.store import Store

from .common import DS, GLM, PILOT, ROOT, WORK, parse, record, save

TYPES = (
    ["条款或数值"] * 7
    + ["罚则"] * 3
    + ["案例或事故"] * 4
    + ["多跳"] * 4
    + ["无答案或越界"] * 2
)


def main():
    a = parse(__doc__)
    s = Store(ROOT / "data/shenru.db")
    groups = {
        t: s.nodes(t)
        for t in ("Clause", "Obligation", "Threshold", "PenaltyCase", "Incident")
    }
    counts = {t: len(v) for t, v in groups.items()}
    print("图谱版本、条数、候选上限", s.current_version(), counts, a.limit)
    if a.dry_run:
        return
    rng = random.Random(20261123)
    held = {}
    for t in ("PenaltyCase", "Incident"):
        held[t] = sorted(n.node_id for n in rng.sample(groups[t], 16))
        groups[t] = [n for n in groups[t] if n.node_id not in held[t]]
    save(
        PILOT / "holdout.json",
        {"graph_version": s.current_version(), "counts": counts, "excluded": held},
    )
    norms = [
        n
        for n in groups["Clause"]
        if n.valid_to is None and len(n.props.get("text", "")) > 35
    ]
    penalties = [n for n in norms if "罚款" in n.props["text"]]
    for i in range(a.limit):
        if i % 20 == 0:
            block = TYPES.copy()
            rng.shuffle(block)
        kind = block[i % 20]
        if kind == "罚则":
            picked = [rng.choice(penalties)]
        elif kind == "案例或事故":
            picked = [rng.choice(groups[rng.choice(["Incident", "PenaltyCase"])])]
        elif kind == "多跳":
            ob = rng.choice([n for n in groups["Obligation"] if n.props.get("penalty")])
            picked = [ob, s.get_node(ob.props["doc"] + "#" + ob.props["clause"])]
        else:
            picked = [
                rng.choice(
                    rng.choice([norms, groups["Threshold"], groups["Obligation"]])
                )
            ]
        # 已出版的题材料和编号冻结；仍推进同一伪随机序列，增大上限可续出。
        if (WORK / "sources" / f"FT{i + 1:05}.json").is_file():
            continue
        if kind == "多跳":
            picked.append(s.get_node(ob.props["doc"] + "#" + ob.props["penalty"]))
        material = [
            {"node_id": n.node_id, "label": n.label, "props": n.props} for n in picked
        ]
        row = {
            "id": f"FT{i + 1:05}",
            "index": i,
            "kind": kind,
            "teacher": DS if (i // 20 + i) % 2 == 0 else GLM,
            "source_ids": [n.node_id for n in picked],
            "material": material,
        }
        record("sources", row)
    s.close()


if __name__ == "__main__":
    main()
