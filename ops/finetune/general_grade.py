"""通用能力检查的确定性评分，不依赖裁判模型。"""
from __future__ import annotations

import json
import re
import argparse
from pathlib import Path
from typing import Any


def content_of(row: dict[str, Any]) -> str:
    return str(row.get("answer", row.get("content", ""))).strip()


def _json_equal(text: str, expected: Any) -> bool:
    try:
        return json.dumps(json.loads(text), sort_keys=True) == json.dumps(expected, sort_keys=True)
    except json.JSONDecodeError:
        return False


def grade_authored(question: dict[str, Any], answer: str, tool_calls: list[dict[str, Any]] | None = None) -> bool:
    """按题目中的公开、固定 judge 元数据评分。"""
    judge = question["judge"]
    kind = judge["kind"]
    normalized = answer.strip()
    if kind == "json":
        return _json_equal(normalized, judge["expected"])
    if kind == "exact":
        return normalized == judge["expected"]
    if kind == "number":
        return normalized == judge["expected"]
    if kind == "lines":
        return normalized.splitlines() == judge["expected"]
    if kind == "table":
        lines = normalized.splitlines()
        if len(lines) != 3:
            return False
        def cells(line):
            return [cell.strip() for cell in line.strip().strip("|").split("|")]
        header, divider, data = map(cells, lines)
        return (header == cells(judge["expected"][0]) and data == cells(judge["expected"][2])
                and len(divider) == len(header) and all(re.fullmatch(r":?-{3,}:?", x) for x in divider))
    if kind == "choice":
        return normalized == judge["expected"]
    if kind == "translation":
        # 任务仅以是否混入源语言文字评分；也要求非空，防止空答误过。
        target = "[一-鿿]" if judge["forbidden"] == "[A-Za-z]" else "[A-Za-z]"
        return bool(re.search(target, normalized)) and not re.search(judge["forbidden"], normalized)
    if kind == "tool":
        calls = tool_calls or []
        if judge["expected"] is None:
            return not calls and normalized.rstrip("。！!") == judge["answer"]
        if len(calls) != 1 or calls[0].get("name") != judge["expected"]["name"]:
            return False
        return calls[0].get("arguments") == judge["expected"]["arguments"]
    raise ValueError(f"未知评分类型：{kind}")


def grade_ceval(answer: str, expected: str) -> bool:
    return answer.strip().upper() == expected.strip().upper()


def paired(a: dict[str, bool], b: dict[str, bool]) -> dict[str, int]:
    if set(a) != set(b):
        raise ValueError("配对比较的题号集合不一致")
    return {"both_correct": sum(a[key] and b[key] for key in a), "both_wrong": sum(not a[key] and not b[key] for key in a),
            "wrong_to_right": sum(not a[key] and b[key] for key in a), "right_to_wrong": sum(a[key] and not b[key] for key in a)}


def score(answers_path: Path, authored_path: Path, manifest_path: Path) -> dict[str, Any]:
    """评分一份 124 题断点答案，并拒绝缺题、重题或未知题。"""
    authored = {row["id"]: row for row in json.loads(authored_path.read_text("utf-8"))}
    manifest = json.loads(manifest_path.read_text("utf-8"))
    ceval = {f"C:{row['subject']}:{row['row']}": row["answer"] for row in manifest}
    expected = set(authored) | set(ceval)
    rows = [json.loads(line) for line in answers_path.read_text("utf-8").splitlines() if line.strip()]
    got = [row.get("id") for row in rows]
    if len(got) != len(set(got)) or set(got) != expected:
        raise ValueError("答案必须恰好覆盖一次 20 道自编题和 104 道 C-Eval 抽样题")
    detailed: dict[str, bool] = {}
    for row in rows:
        item_id = row["id"]
        if item_id in authored:
            detailed[item_id] = grade_authored(authored[item_id], content_of(row), row.get("tool_calls"))
        else:
            detailed[item_id] = grade_ceval(content_of(row), ceval[item_id])
    return {"total": len(detailed), "passed": sum(detailed.values()),
            "authored": {"total": len(authored), "passed": sum(detailed[key] for key in authored)},
            "ceval": {"total": len(ceval), "passed": sum(detailed[key] for key in ceval)}, "by_id": detailed}


def main() -> None:
    repo = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description="通用能力检查的确定性评分")
    parser.add_argument("--answers", type=Path, required=True)
    parser.add_argument("--authored", type=Path, default=repo / "data/eval/general/authored.json")
    parser.add_argument("--manifest", type=Path, default=repo / "data/eval/general/ceval-sample.json")
    parser.add_argument("--out", type=Path, required=True)
    options = parser.parse_args()
    result = score(options.answers, options.authored, options.manifest)
    options.out.parent.mkdir(parents=True, exist_ok=True)
    options.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"通过 {result['passed']}/{result['total']}（自编 {result['authored']['passed']}/20；C-Eval {result['ceval']['passed']}/104）")


if __name__ == "__main__":
    main()
