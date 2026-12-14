"""聚合已留档开发轮次；不加载任何未被明确指定的题目或结果。"""
import argparse
import json
from pathlib import Path


def summarize(directories, excluded=()):
    packs = []
    model_rows = {}
    for directory in directories:
        for path in Path(directory).glob("*-pack.json"):
            if path.name.startswith("候选"):
                continue
            packs.extend(json.loads(path.read_text(encoding="utf-8"))["逐题"])
        for path in Path(directory).glob("e5-score-*.json"):
            model = "DeepSeek Flash" if "dsflash" in path.name else "GLM-5.3"
            model_rows.setdefault(model, []).extend(json.loads(path.read_text(encoding="utf-8"))["rows"])
    total = sum(r["total"] for r in packs)
    result = {"题数": len(packs), "依据全中率": sum(r["pack_hit_all"] for r in packs) / len(packs),
              "必须写覆盖率": sum(r["required_hit"] for r in packs) / total if total else None,
              "平均条数": sum(r["required_count"] for r in packs) / len(packs),
              "平均字数": sum(r["required_chars"] for r in packs) / len(packs),
              "最大包长度": max(r["pack_chars"] for r in packs)}
    for name, rows in model_rows.items():
        judged = [r for r in rows if r.get("strict") is not None]
        remaining = [r for r in judged if r["id"] not in excluded]
        result[name] = {"总题数": len(rows), "已评": len(judged), "严格正确率": sum(bool(r["strict"]) for r in judged) / len(judged) if judged else None,
                        "禁止内容题数": sum(bool(r.get("must_not_hit")) for r in judged),
                        "剔除EF后题数": len(remaining), "剔除EF后正确率": sum(bool(r["strict"]) for r in remaining) / len(remaining) if remaining else None}
    return result


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("directories", type=Path, nargs="+")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--exclude", nargs="*", default=[])
    a = ap.parse_args()
    text = json.dumps(summarize(a.directories, a.exclude), ensure_ascii=False, indent=2)
    if a.out:
        a.out.write_text(text, encoding="utf-8")
    print(text)
