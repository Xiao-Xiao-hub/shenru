# 2026-11-23 在 Mac 验证抽样，随后在贵阳一 910B4 核对全部抽中轮次。
"""从已清洗验证集按固定种子抽样，按原始记录的确切内容找回 v1 来历。"""

import argparse
import json
import random
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("clean", type=Path)
parser.add_argument("parent", type=Path)
parser.add_argument("output", type=Path)
parser.add_argument("--seed", type=int, default=20261123)
parser.add_argument("--count", type=int, default=40)
args = parser.parse_args()
source = (args.parent / "val.swift.jsonl").read_text().splitlines()
by_text = {text: line for line, text in enumerate(source, 1)}
assert len(by_text) == len(source)
meta = {
    r["line"]: r
    for r in map(
        json.loads, (args.parent / "provenance.jsonl").read_text().splitlines()
    )
    if r["split"] == "val"
}
clean = (args.clean / "val.swift.jsonl").read_text().splitlines()
chosen = sorted(random.Random(args.seed).sample(range(1, len(clean) + 1), args.count))
args.output.mkdir(parents=True, exist_ok=True)
with (
    (args.output / "val.swift.jsonl").open("w") as data,
    (args.output / "provenance.jsonl").open("w") as provenance,
):
    for sample, line in enumerate(chosen, 1):
        original = by_text[clean[line - 1]]
        m = meta[original]
        print(clean[line - 1], file=data)
        row = {
            k: m[k]
            for k in (
                "id",
                "part",
                "split",
                "kind",
                "format",
                "missing",
                "source_ids",
                "question",
            )
        }
        print(
            json.dumps(
                dict(row, line=sample, clean_line=line, source_line=original),
                ensure_ascii=False,
            ),
            file=provenance,
        )
(args.output / "sample.json").write_text(
    json.dumps(dict(seed=args.seed, population=len(clean), lines=chosen), indent=2)
    + "\n"
)
