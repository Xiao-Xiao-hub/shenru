"""读取实用评分及历史严格评分，生成并列结果。运行 uv run python -m eval.practical_summary。"""
from __future__ import annotations

import json
import random

from eval.e5_practical import OUT, annotation_count, inputs, metrics, score_directory
from eval.final_summary import SETS, TYPES, TYPE_CN, files

LABELS = {"dsflash": "DeepSeek Flash + 工具", "glm53": "GLM-5.3 + 工具",
          "pangu": "华为盘古 + 工具", "local-qwen35": "本地 Qwen3.5 9B，直连",
          "nexent-qwen35-9b": "本地 Qwen3.5 9B，经 Nexent"}
NEW = ("heldout", "blinda", "blindb")


def read_scores(directory=OUT, *, rule="practical"):
    """以题库为分母核对逐题成绩，防止丢题的文件进入汇总。"""
    results = {}
    for model in LABELS:
        for subset, _ in SETS:
            gold, _ = inputs(model, subset)
            ids = {q["id"] for q in gold}
            path = score_directory(directory, rule) / f"{model}-{subset}.json"
            rows = []
            if path.exists():
                saved = json.loads(path.read_text(encoding="utf-8"))
                rows = saved["rows"]
                if saved["规则"] != rule:
                    raise ValueError(f"{path.name} 的实用口径版本不符")
                if {r["id"] for r in rows} != ids or len(rows) != len(ids):
                    raise ValueError(f"{path.name} 的评分题号不完整或重复")
            original, _, _ = files(subset, model)
            # 盘古严格评分由另一进程生成；分支冻结之后补齐的原始评分随实用报告留副本。
            if original is None and model == "pangu":
                name = "orig120" if subset == "report80" else subset
                archived = directory / "严格对照" / f"e5-score-e5-answers-{name}-pangu.json"
                if archived.is_file():
                    original = json.loads(archived.read_text(encoding="utf-8"))
            strict = {r["id"]: r for r in (original or {}).get("rows", []) if r["id"] in ids}
            results[model, subset] = [
                {**r, "model": model, "subset": subset, "v1": strict.get(r["id"])} for r in rows
            ]
    return results


def audit_sample(results, *, rule="practical"):
    """抽严格失分但可用的 20 题、C/D 的 10 题；第二版再抽严格正确的 10 题。"""
    rows = sorted((r for group in results.values() for r in group),
                  key=lambda r: (r["model"], r["subset"], r["id"]))
    rng = random.Random(20261123 if rule == "practical2" else 20261122)
    seen = set()
    selected = []
    pools = [(20, [r for r in rows if (r["v1"] or {}).get("strict") is False and r["grade"] in ("A", "B")]),
             (10, [r for r in rows if r["grade"] in ("C", "D")])]
    if rule == "practical2":
        pools.append((10, [r for r in rows if (r["v1"] or {}).get("strict") is True]))
    for size, candidates in pools:
        rng.shuffle(candidates)
        batch = []
        for row in candidates:
            if row["id"] in seen:
                continue
            seen.add(row["id"])
            batch.append(row)
            if len(batch) == size:
                break
        if len(batch) != size:
            raise ValueError("可抽查的独立题号不足")
        selected.extend(batch)
    return selected


def pct(x):
    return f"{100*x:.1f}%"


def strict_rate(rows):
    flags = [(r["v1"] or {}).get("strict") for r in rows]
    return pct(sum(flags) / len(flags)) if flags and all(type(f) is bool for f in flags) else "—"


def cell(rows):
    return strict_rate(rows) + " ｜ " + rate_triplet(rows) if rows else "—"


def groups(results, model):
    parts = [results[model, subset] for subset, _ in SETS]
    new = [r for part in parts[1:] for r in part] if all(parts[1:]) else []
    return parts + [new]


def rate_triplet(rows):
    if not rows:
        return "—"
    m = metrics(rows)
    return " / ".join(pct(m[k]) for k in ("实用正确率", "误导率", "严重错误率"))


def comparison_row(label, group, first, second):
    strict = strict_rate(second)
    return (f"| {label} | {group} | {strict} | {rate_triplet(first)} | "
            f"{rate_triplet(second)} | {annotation_count(second)} |")


def tables(first, second):
    """两版按同一批题逐题比较，缺组的中间结果不能作为正式汇总。"""
    for key, rows in second.items():
        if not rows or [r["id"] for r in rows] != [r["id"] for r in first[key]]:
            raise ValueError(f"两版答卷未齐：{key}")

    names = [label for _, label in SETS] + ["新题合计 158 题"]
    output = ["## 总表", "",
              "实用口径的三项依次为实用正确率 / 误导率 / 严重错误率，以全组题数为分母。"
              "实用正确率取双评一致可用的下限。附注不准确按第二版两位评审的最终 issues 统计，"
              "任一方命中即计一题，同题只计一次。", ""]
    columns = "严格正确率（v1） | 第一版三项比率 | 第二版三项比率 | 附注不准确（题） |"
    divider = "|---|---|---:|---|---|---:|"
    output += ["| 作答方式 | 题集 | " + columns, divider]
    for model, label in LABELS.items():
        for name, old, new in zip(names, groups(first, model), groups(second, model)):
            output.append(comparison_row(label, name, old, new))

    output += ["", "## 分题型（158 道新题）", "",
               "| 作答方式 | 题型 | " + columns, divider]
    for model, label in LABELS.items():
        old, new = groups(first, model)[-1], groups(second, model)[-1]
        for t in TYPES:
            output.append(comparison_row(label, TYPE_CN[t], [r for r in old if r["type"] == t],
                                         [r for r in new if r["type"] == t]))

    output += ["", "## 第二版等级计数及争议上下限", "",
               "双方同侧取较严等级，跨侧分歧才复判。最终仍跨侧的题计争议，其中任一方判 D 的也计入 D。"
               "其余争议单列。空回答单列且计入分母。下限仅计一致可用，上限加上全部争议。", "",
               "| 作答方式 | 题集 | 总数 | A | B | C | D | 无回答 | 争议 | 争议中有 D | 正确率下限 | 正确率上限 | 附注不准确（题） |",
               "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for model, label in LABELS.items():
        for name, rows in zip(names, groups(second, model)):
            m = metrics(rows)
            counts = [str(m[k]) for k in ("题数", "A", "B", "C", "D", "无回答", "争议", "其中涉及D的争议")]
            values = counts + [pct(m["实用正确率"]), pct(m["争议按可用算"]), str(annotation_count(rows))]
            output.append(f"| {label} | {name} | " + " | ".join(values) + " |")
    return "\n".join(output) + "\n"


def main():
    report = tables(read_scores(), read_scores(rule="practical2"))
    (OUT / "汇总.md").write_text(
        "# 冻结答卷实用口径汇总（第二版）\n\n"
        "第一版，抽查显示偏宽，已由第二版替代。[第一版完整汇总](第一版汇总.md)\n\n" + report,
        encoding="utf-8")


if __name__ == "__main__":
    main()
