"""从不可变会话记录生成可读投影，不改写原始 JSON / SSE。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from ask import summarize
from setup import ROOT, write_json


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("round")
    args = parser.parse_args()
    directory = ROOT / "nexent/transcripts" / args.round
    projected = []
    for path in sorted(directory.glob("[0-9][0-9].json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        raw = path.with_suffix(".sse").read_bytes()
        if hashlib.sha256(raw).hexdigest() != record["sse_sha256"]:
            raise ValueError(f"原始流哈希不匹配：{path}")
        row = {"number": record["number"], "question": record["question"],
               "source_json": str(path.relative_to(ROOT)),
               "source_sha256": hashlib.sha256(path.read_bytes()).hexdigest(), **summarize(record)}
        projected.append(row)
        print(f"{row['number']}：{row['seconds']} 秒，持久化状态 {row['persisted_status']}，"
              + " → ".join(c["name"] for c in row["tools"]))
    write_json(directory / "projection.json", projected)
    md = [f"# {args.round} 原始记录的回答投影", "", "这是协议解析结果，不代表答案已经通过人工验收。", ""]
    for row in projected:
        md.extend([f"## 第 {row['number']} 题", "", row["question"], "", row["answer"] or "未取得回答。", ""])
    (directory / "回答投影.md").write_text("\n".join(md), encoding="utf-8")


if __name__ == "__main__":
    main()
