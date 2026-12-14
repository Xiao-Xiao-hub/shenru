"""盲测 C 入库前的裁定，以及让训练数据避开盲测 C。

1. 裁定：复核人标为“建议剔除”“有争议”的题全部去掉（与盲测 A 的做法相同）；与旧题集字面重合
   （规范化后相同，或有连续 13 个字符相同）的题也去掉。与旧题集只是语义相近的题保留——旧题集
   没有进过训练，训练数据出题时还专门避开了它们。
2. 训练数据避开盲测 C：训练 / 验证对话里，题干与任何一道盲测 C 字面重合或余弦 > 0.75 的，
   整条排除，另存为 data/finetune/v1c/。口径与训练数据对旧题集的排重相同（ops/finetune/dedup.py，
   bge-small-zh-v1.5 归一化向量）。盲测题本身不因为像训练题而被删，题集不受训练数据影响。

本脚本只打印题号、行号和分数，不打印题目内容。
用法：PYTHONPATH=. uv run --extra embed python data/eval/blind/dedup_blind_c.py <blind_c.reviewed.jsonl 所在目录> [--write]
"""
import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np

from ops.finetune.dedup import Literal, corpus, vectors
from shenru.embed import VectorIndex
from shenru.store import Store

ROOT = Path(__file__).resolve().parents[3]
LINE = 0.75
V1 = ROOT / "data/finetune/v1"
V1C = ROOT / "data/finetune/v1c"


def load(p):
    return [json.loads(x) for x in Path(p).read_text(encoding="utf-8").splitlines() if x.strip()]


def main():
    src = Path(sys.argv[1])
    write = "--write" in sys.argv
    reviewed = load(src / "blind_c.reviewed.jsonl")
    status = Counter(r["review"]["status"] for r in reviewed)
    removed = {r["id"]: "复核：" + r["review"]["status"] for r in reviewed if r["review"]["status"] not in ("ok", "fixed")}
    old = [(f, i, q) for f, i, q in corpus() if "blind_c" not in f]
    lit_old = Literal([e[2] for e in old])
    for r in reviewed:
        if r["id"] not in removed:
            why, k = lit_old.match(r["question"])
            if why:
                removed[r["id"]] = f"与旧题集{why}（{old[k][0]} {old[k][1]}）"
    final = [r for r in reviewed if r["id"] not in removed]

    model = VectorIndex(Store()).model
    prov = load(V1 / "provenance.jsonl")
    cm = vectors(model, [r["question"] for r in final])
    lit_c = Literal([r["question"] for r in final])
    uniq = sorted({p["question"] for p in prov})
    um = vectors(model, uniq)
    sims = um @ cm.T                      # 训练题 × 盲测题
    near = {}
    for k, q in enumerate(uniq):
        why, j = lit_c.match(q)
        best = int(sims[k].argmax())
        if why:
            near[q] = {"原因": why, "盲测题": final[j]["id"], "余弦": round(float(sims[k][j]), 4)}
        elif sims[k][best] > LINE:
            near[q] = {"原因": f"余弦 > {LINE}", "盲测题": final[best]["id"], "余弦": round(float(sims[k][best]), 4)}
    drop_rows = [p for p in prov if p["question"] in near]
    keep = Counter((p["split"]) for p in prov if p["question"] not in near)
    kinds = Counter(p["kind"] for p in prov if p["question"] not in near)
    fmts = Counter(p["format"] for p in prov if p["question"] not in near)
    per_c = (sims.max(axis=0))
    summary = {
        "复核结论": dict(status), "裁定剔除": removed, "盲测 C 最终题数": len(final),
        "最终各类型": dict(Counter(r["type"] for r in final)), "最终难度": dict(Counter(r["difficulty"] for r in final)),
        "排重线": LINE, "训练题数（不同题干）": len(uniq), "因接近盲测 C 排除的题干": len(near),
        "排除的对话": dict(Counter(p["split"] for p in drop_rows)), "保留的对话": dict(keep),
        "保留对话题型": dict(kinds), "保留对话格式": dict(fmts),
        "排除后每道盲测题与训练题的最大余弦": {
            "中位": round(float(np.median([float(sims[[k for k, q in enumerate(uniq) if q not in near], j].max()) for j in range(len(final))])), 4),
            "最大": round(float(max(float(sims[[k for k, q in enumerate(uniq) if q not in near], j].max()) for j in range(len(final)))), 4),
        },
        "排除前每道盲测题与训练题的最大余弦": {"中位": round(float(np.median(per_c)), 4), "最大": round(float(per_c.max()), 4)},
    }
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    if not write:
        return
    out = ROOT / "data/eval/blind"
    original = load(src / "blind_c.jsonl")
    (out / "e5_qa_blind_c.original.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in original), encoding="utf-8")
    (out / "e5_qa_blind_c.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in final), encoding="utf-8")
    V1C.mkdir(exist_ok=False)
    for split in ("train", "val"):
        bad = {p["line"] for p in drop_rows if p["split"] == split}
        for fmt in ("swift", "factory"):
            lines = (V1 / f"{split}.{fmt}.jsonl").read_text(encoding="utf-8").splitlines()
            assert len(lines) == sum(1 for p in prov if p["split"] == split)
            (V1C / f"{split}.{fmt}.jsonl").write_text("".join(l + "\n" for n, l in enumerate(lines, 1) if n not in bad), encoding="utf-8")
    (V1C / "dataset_info.json").write_text((V1 / "dataset_info.json").read_text(encoding="utf-8"), encoding="utf-8")
    (V1C / "exclusions.json").write_text(json.dumps({
        "说明": "v1 中题干与盲测 C 任一题字面重合或余弦 > 0.75 的对话，训练前排除；其余与 v1 逐行相同",
        "summary": summary,
        "排除的对话": [{"id": p["id"], "split": p["split"], "line": p["line"], "format": p["format"], "kind": p["kind"], **near[p["question"]]} for p in drop_rows],
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print("已写入", out, "和", V1C)


if __name__ == "__main__":
    main()
