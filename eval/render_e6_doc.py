"""从完整实测结果生成文档表格与差距记录，避免手工抄错数字。"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "eval/results"
FIELDS = ("modality", "element", "subject", "verify", "severity")


def pct(value: float | None) -> str:
    return "未测" if value is None else f"{value * 100:.2f}%"


def metric(value: dict) -> str:
    return f"{pct(value['rate'])}（{value['correct']}/{value['total']}）"


def number(value: float | None) -> str:
    return "未测" if value is None else f"{value:.2f}"


def main() -> None:
    selected = {}
    for path in sorted(RESULTS.glob("e6-*.json")):
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if data.get("status") != "实测完成":
            continue
        key = data["document"], data["backend"]
        if key not in selected or data["finished"] > selected[key][1]["finished"]:
            selected[key] = path, data
    keys = [(doc, backend) for doc in ("GB46768-2025", "MEM13-2023") for backend in ("local", "reference")]
    if any(key not in selected for key in keys):
        raise SystemExit("两份文件、两种模型的实测尚未全部完成，保留原文档。")
    labels = {"local": "本地小模型", "reference": "大模型参考"}
    rows = [selected[k] for k in keys]
    lines = ["以下表格由 `eval/render_e6_doc.py` 直接读取结果 JSON 生成。百分数仅做显示舍入；分子、分母和逐条状态保留在原始文件中。", "",
             "| 结果文件 | 模型 | 候选数 | 金标条目 / 唯一条款 |", "|---|---|---:|---:|"]
    for p, r in rows:
        i = r["identification"]
        lines.append(f"| [{p.name}](../eval/results/{p.name}) | {r['model']} | {r['candidate_count']} | {i['gold_obligations']} / {i['gold_unique_clauses']} |")
    lines += ["", "### 识别和字段", "", "| 文件 | 查准 | 查全 | F1 | 漏检条款数 | 多报条款数 |", "|---|---:|---:|---:|---:|---:|"]
    for doc in ("GB46768-2025", "MEM13-2023"):
        i = selected[doc, "local"][1]["identification"]
        lines.append(f"| {doc} | {pct(i['precision'])} | {pct(i['recall'])} | {pct(i['f1'])} | {len(i['missed'])} | {len(i['extra'])} |")
    lines += ["", "| 文件 / 模型 | 方法 | 情态 | 环节 | 主体 | 核验方式 | 严重程度 | 微平均 | 五字段全对 |", "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for _, r in rows:
        for mode, label in (("rule", "仅规则"), ("llm", "仅模型"), ("consensus", "规则模型一致法")):
            f = r["fields"][mode]
            values = " | ".join(pct(f[k]["rate"]) for k in FIELDS)
            lines.append(f"| {r['document']} / {labels[r['backend']]} | {label} | {values} | {metric(f['micro'])} | {metric(f['all_fields'])} |")
    lines += ["", "一致法拒答计错，因此微平均可能低于任一单独方法；它的作用是分流，不是无代价提高覆盖率。", "",
              "### 人工队列", "", "| 文件 / 模型 | 高 / 低置信候选数 | 高置信全对 | 低置信全对 | 逐条人工占比 | 修正后已检出范围 | 修正后整体 |", "|---|---:|---:|---:|---:|---:|---:|"]
    for _, r in rows:
        c = r["confidence"]
        high, low = c["queues"]["batch"], c["queues"]["review"]
        lines.append(f"| {r['document']} / {labels[r['backend']]} | {high['candidate_count']} / {low['candidate_count']} | {metric(high)} | {metric(low)} | {pct(c['manual_review_share'])} | {metric(c['after_low_review_on_detected'])} | {metric(c['after_low_review_end_to_end'])} |")
    lines += ["", "高置信队列仍有错误，不能把未逐条查看的比例直接当作安全可节省的工时。各队列准确率按金标条目加误报计分，候选数按候选计数，两者分母可能不同。", "",
              "### 表达式", "", "| 文件 / 模型 | 首次语法 | 首次路径 | 最终语法 | 最终路径 | 可用建议 | check匹配行为 | 引擎端到端 |", "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for _, r in rows:
        e = r["expressions"]
        values = " | ".join(metric(e[k]) for k in ("first_syntax", "first_paths", "final_syntax", "final_paths", "usable", "behavior", "engine_behavior_end_to_end"))
        lines.append(f"| {r['document']} / {labels[r['backend']]} | {values} |")
    lines.append("")
    for _, r in rows:
        e = r["expressions"]
        lines.append(f"- {r['document']} / {labels[r['backend']]}：测试作业 {e['test_job_count']} 个，其中原始示例之外的单缺陷变体 {len(r['test_jobs'])-1} 个；金标 check 在这些作业上出现不同状态的匹配义务 {e['informative_rows']} 条。")
    lines += ["", "### 资源和大模型差距", "", "| 文件 / 模型 | 量化 | 秒 / 候选 | 秒 / 输入条款 | 模型显存峰值 MiB | 已记录 Token | 缓存命中 | 失败调用 |", "|---|---|---:|---:|---:|---:|---:|---:|"]
    for _, r in rows:
        a = r["resources"]
        lines.append(f"| {r['document']} / {labels[r['backend']]} | {a.get('quantization') or '未披露'} | {number(a['mean_seconds_per_candidate'])} | {number(a['mean_seconds_per_input_clause'])} | {number(a['model_vram_peak_mib'])} | {a['total_tokens']} | {a['cache_hits']} | {a['failed_calls']} |")
    comparison = {"definition": "大模型指标减小模型指标，单位为百分点；负数表示本次小模型更高", "documents": {}}
    for doc in ("GB46768-2025", "MEM13-2023"):
        small, large = selected[doc, "local"][1], selected[doc, "reference"][1]
        diff = {"llm_micro_gap_points": (large["fields"]["llm"]["micro"]["rate"]-small["fields"]["llm"]["micro"]["rate"])*100,
                "expression_behavior_gap_points": (large["expressions"]["behavior"]["rate"]-small["expressions"]["behavior"]["rate"])*100,
                "engine_end_to_end_gap_points": (large["expressions"]["engine_behavior_end_to_end"]["rate"]-small["expressions"]["engine_behavior_end_to_end"]["rate"])*100,
                "source_files": [selected[doc, b][0].name for b in ("local", "reference")]}
        comparison["documents"][doc] = diff
        lines += ["", f"{doc} 的大模型减小模型差值：模型字段微平均 {diff['llm_micro_gap_points']:.2f} 个百分点，check 匹配行为 {diff['expression_behavior_gap_points']:.2f} 个百分点，引擎端到端 {diff['engine_end_to_end_gap_points']:.2f} 个百分点。"]
    (RESULTS / "comparison.json").write_text(json.dumps(comparison, ensure_ascii=False, indent=2), encoding="utf-8")
    verification = json.loads((RESULTS / "verification.json").read_text(encoding="utf-8-sig"))
    lines += ["", "差值可在 [comparison.json](../eval/results/comparison.json) 核对。", "",
              f"验收测试最后一行：`{verification['pytest_last_line']}`。金标隔离、受保护文件差异及模型配置见 [verification.json](../eval/results/verification.json)；候选图谱冒烟见 [graph-smoke.json](../eval/results/graph-smoke.json)。"]
    doc_path = ROOT / "docs/半自动本体构建.md"
    content = doc_path.read_text(encoding="utf-8")
    before, rest = content.split("<!-- E6_RESULTS_START -->", 1)
    _, after = rest.split("<!-- E6_RESULTS_END -->", 1)
    doc_path.write_text(before + "<!-- E6_RESULTS_START -->\n" + "\n".join(lines) + "\n<!-- E6_RESULTS_END -->" + after, encoding="utf-8")
    print("文档表格及模型差距已从完整实测生成。")


if __name__ == "__main__":
    main()
