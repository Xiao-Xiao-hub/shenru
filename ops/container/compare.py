"""逐字段对照仓库基线或另一次架构实测，保留排序、耗时和路径的差异。"""
import argparse
import itertools
import json
from pathlib import Path

BASELINES = {
    "e1": "e1-20261117-190356.json",
    "e2": "e2-20261117-190433.json",
    "e3-files": "e3-files-20261117-190445.json",
    "e4": "e4-20261117-190904.json",
}


def result(directory, prefix):
    matches = list(directory.glob(f"{prefix}-[0-9]*.json"))
    if len(matches) != 1:
        raise ValueError(f"{directory} 中 {prefix} 应恰有一个结果，实际找到 {len(matches)} 个")
    return matches[0]


def compare(left, right, path, differences):
    if type(left) is type(right):
        if isinstance(left, dict) and left.keys() == right.keys():
            return sum(compare(left[k], right[k], [*path, k], differences) for k in left)
        if isinstance(left, list) and len(left) == len(right):
            return sum(compare(a, b, [*path, i], differences) for i, (a, b) in enumerate(zip(left, right)))
        if left == right:
            return 1
    differences.append({"字段": path, "参照": left, "本次": right})
    return 1


def vectors(reference, actual):
    rows = []
    with (reference / "vector.jsonl").open() as ref, (actual / "vector.jsonl").open() as got:
        for a, b in itertools.zip_longest(ref, got):
            a, b = json.loads(a), json.loads(b)
            assert (a["id"], a["题面"]) == (b["id"], b["题面"])
            x, y = a["前十名"], b["前十名"]
            assert len(x) == len(dict(x)) == len(y) == len(dict(y)) == 10
            scores = [abs(score - dict(y)[node]) for node, score in x if node in dict(y)]
            rows.append({"id": a["id"], "首位相同": x[0][0] == y[0][0],
                         "前十同位数": sum(p[0] == q[0] for p, q in zip(x, y)),
                         "前十共有数": len(scores), "共有节点分数相同数": scores.count(0),
                         "共有节点最大绝对分差": max(scores, default=None)})
    assert len(rows) == len({row["id"] for row in rows}) == 20
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("actual", type=Path)
    parser.add_argument("--reference", type=Path, help="另一架构新生成的结果目录（默认使用仓库既有基线）")
    args = parser.parse_args()
    report = {}
    for prefix, filename in BASELINES.items():
        ref = result(args.reference, prefix) if args.reference else Path("eval/results") / filename
        got = result(args.actual, prefix)
        diffs = []
        count = compare(json.loads(ref.read_text()), json.loads(got.read_text()), [], diffs)
        report[prefix] = {"参照文件": ref.name, "本次文件": got.name, "比较项": count, "差异": diffs}
    if args.reference:
        report["向量"] = vectors(args.reference, args.actual)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
