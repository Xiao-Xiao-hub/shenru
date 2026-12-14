"""只比较明确指定的已评分开发结果，生成逐题退步复核入口。"""
import argparse
import json
from pathlib import Path


def load(directories):
    result = {}
    for directory in directories:
        for path in Path(directory).glob("e5-score-*.json"):
            model = "DeepSeek Flash" if "dsflash" in path.name else "GLM-5.3"
            for row in json.loads(path.read_text(encoding="utf-8"))["rows"]:
                if row.get("strict") is None:
                    raise ValueError(f"尚未评完：{path}/{row['id']}")
                result[model, row["id"]] = row
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--before", type=Path, nargs="+", required=True)
    ap.add_argument("--after", type=Path, required=True)
    args = ap.parse_args()
    before, after = load(args.before), load([args.after])
    if before.keys() != after.keys():
        raise ValueError("比较的题号和模型必须完全相同")
    out = []
    for key, row in after.items():
        old = before[key]
        if old["strict"] != row["strict"] or old.get("must_not_hit") != row.get("must_not_hit"):
            out.append({"模型": key[0], "题号": key[1], "前轮严格正确": old["strict"],
                        "本轮严格正确": row["strict"], "前轮禁止内容": old.get("must_not_hit"),
                        "本轮禁止内容": row.get("must_not_hit"),
                        "变化": "退步" if old["strict"] and not row["strict"] else "改善" if row["strict"] else "禁止内容变化"})
    (args.after / "逐题变化.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
