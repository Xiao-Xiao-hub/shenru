"""从既有结果生成分组报告；不调用模型，不改变 E5 评分口径。"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "eval/results"
NAMES = ("dsflash-pack", "dsflash-pack-v2", "dsflash-pack-v2-check")
LABELS = ("改动前", "改动后", "改动后加自查")
TYPES = {"threshold": "数值界限", "requirement": "要求流程", "temporal": "时间版本",
         "penalty": "罚则", "scope": "适用范围", "multi_hop": "多跳", "case": "案例", "unanswerable": "无答案"}


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def aggregate(rows):
    judged = [r for r in rows if r.get("strict") is not None]
    return {"题数": len(rows), "已评": len(judged), "严格正确": sum(bool(r["strict"]) for r in judged),
            "严格正确率": round(sum(bool(r["strict"]) for r in judged) / len(judged), 3) if judged else None}


def main():
    # 已冻结实现后的最终报告允许读取原 120 题；只用 id/type/顺序分组，不用于调参。
    questions = [json.loads(line) for line in (ROOT / "data/eval/e5_qa.jsonl").read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    dev = {q["id"] for i, q in enumerate(questions) if i % 3 == 0}
    result = {}
    runtime = {}
    for name in NAMES:
        score = read(RESULTS / f"e5-score-e5-answers-{name}.json")
        rows = score["rows"]
        if len(rows) != 120 or any(r.get("strict") is None for r in rows):
            raise RuntimeError(f"{name} 尚未完成 120 题评分")
        groups = {"全部": rows, "开发": [r for r in rows if r["id"] in dev], "其余": [r for r in rows if r["id"] not in dev]}
        result[name] = {key: {"总体": aggregate(rs), "分题型": {t: aggregate([r for r in rs if r["type"] == t]) for t in TYPES}} for key, rs in groups.items()}
        answers = [json.loads(s) for s in (RESULTS / f"e5-answers-{name}.jsonl").read_text(encoding="utf-8").splitlines() if s.strip()]
        usage = [u for r in answers for u in r.get("usage", []) if u]
        increments = []
        for r in answers:
            u = r.get("usage", [])
            if len(u) >= 2 and len(r.get("tool_calls", [])) == 1 and u[0] and u[1]:
                increments.append(u[1]["prompt_tokens"] - u[0]["prompt_tokens"])
        runtime[name] = {"回答数": len(answers), "接口错误": sum(bool(r.get("error")) for r in answers),
                         "平均秒数": round(sum(r["seconds"] for r in answers) / len(answers), 2),
                         "总输入token": sum(u["prompt_tokens"] for u in usage) if usage else None,
                         "总输出token": sum(u["completion_tokens"] for u in usage) if usage else None,
                         "完整请求最大输入token": max((u["prompt_tokens"] for u in usage), default=None),
                         "单工具后输入增量最大值": max(increments, default=None), "增量观测题数": len(increments),
                         "自查跳过数": sum(bool(r.get("self_check", {}).get("skipped")) for r in answers)}
    (RESULTS / "pack-draft-comparison.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    (RESULTS / "pack-draft-runtime.json").write_text(json.dumps(runtime, ensure_ascii=False, indent=2), encoding="utf-8")
    before = read(RESULTS / "e5-pack-before.json")
    after = read(RESULTS / "e5-pack-after.json")
    lines = ["\n## 实测数字", "", "### 依据覆盖率", "", "| 子集 | 改动前全部 / 至少一条 | 改动后全部 / 至少一条 |", "|---|---|---|"]
    for key in ("全部", "开发", "报告"):
        a, b = before["依据包"][key], after["依据包"][key]
        lines.append(f"| {key}（{a['n']} 题） | {a['全部命中']:.3f} / {a['至少命中一条']:.3f} | {b['全部命中']:.3f} / {b['至少命中一条']:.3f} |")
    lines += ["", "### 必须写清单", "", "改动前没有清单，该指标不适用。新增指标不是问答正确率。", "", "| 子集 | 标准锚点微平均覆盖率 | 题级全部 / 至少一条 | 平均条数 | 平均字符数 |", "|---|---|---|---|---|"]
    for key in ("全部", "开发", "报告"):
        r = after["必须写清单"][key]
        lines.append(f"| {key} | {r['标准锚点覆盖率']:.3f} | {r['全部命中']:.3f} / {r['至少命中一条']:.3f} | {r['平均条数']} | {r['平均字数']} |")
    lines += ["", f"完整依据包平均 / 最大字符数：改动前 {before['依据包平均字数']} / {before['依据包最大字数']}，改动后 {after['依据包平均字数']} / {after['依据包最大字数']}。", "", "### DeepSeek Flash 严格正确率", "", "| 版本 | 全部 120 题 | 开发 40 题 | 其余 80 题 |", "|---|---|---|---|"]
    for name, label in zip(NAMES, LABELS):
        values = [result[name][key]["总体"] for key in ("全部", "开发", "其余")]
        lines.append(f"| {label} | " + " | ".join(f"{r['严格正确率']:.3f}（{r['严格正确']}/{r['已评']}）" for r in values) + " |")
    lines += ["", "下面每格按 **全部 / 开发 / 其余** 列严格正确率。", "", "| 题型 | 改动前 | 改动后 | 改动后加自查 |", "|---|---|---|---|"]
    for t, label in TYPES.items():
        cells = [" / ".join(f"{result[name][key]['分题型'][t]['严格正确率']:.3f}" for key in ("全部", "开发", "其余")) for name in NAMES]
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    lines += ["", "### 实际开销", "", "| 版本 | 平均秒数 | 输入 / 输出 token | 单工具后输入增量最大值（观测题数） | 自查跳过数 |", "|---|---|---|---|---|"]
    for name, label in zip(NAMES, LABELS):
        r = runtime[name]
        lines.append(f"| {label} | {r['平均秒数']} | {r['总输入token']} / {r['总输出token']} | {r['单工具后输入增量最大值']}（{r['增量观测题数']}） | {r['自查跳过数']} |")
    lines += ["", "单工具后输入增量是相邻 API 请求的 prompt_tokens 差，包含工具结果和助手调用信息；只对确有单次工具调用的记录计算，是这部分记录的实测上界，未单独对全部静态包分词。完整多轮请求还可能包含再次检索等历史，不能当成单个包的 token 数。None 表示历史文件未记录用量，不代表零消耗。"]
    lines += ["", "### 工具返回对照（开发集）", "", "以下是原始快照的实际片段；完整结果见 `pack-before-dev.json` 与 `pack-after-final.json`。"]
    old = read(RESULTS / "pack-before-dev.json")
    new = {r["id"]: r for r in read(RESULTS / "pack-after-final.json")}
    for category in ("penalty", "multi_hop", "unanswerable"):
        r = next(r for r in old if r["type"] == category)
        p, q = r["pack"], new[r["id"]]["pack"]
        lines += ["", f"#### {TYPES[category]}：{p['问题']}", "", "改动前：", "", "```json", json.dumps({k: p[k] for k in ("规定", "范围提示", "没有找到", "下一步") if k in p}, ensure_ascii=False, indent=1), "```", "", "改动后：", "", "```json", json.dumps({"作答要点": {"必须写": q['作答要点']['必须写']}, "下一步": q['下一步']}, ensure_ascii=False, indent=1), "```"]
    lines += ["", "### 失败记录", "", "以下只列开发子集，判分原始布尔结果保存在各组评分文件与评审缓存中。"]
    for name, label in zip(NAMES, LABELS):
        rows = read(RESULTS / f"e5-score-e5-answers-{name}.json")["rows"]
        failures = [r for r in rows if r["id"] in dev and not r.get("strict")]
        lines += ["", f"{label}：" + "；".join(f"{r['id']}（{TYPES[r['type']]}，要点 {r.get('kp_hit', '?')}/{r.get('kp_total', '?')}，禁止内容 {r.get('must_not_hit', '?')}）" for r in failures) + "。"]
    lines += ["", "### 结果解释与限制", "",
              "普通组的组合改动比基线多答对 4 题（108 → 112），但多跳题从 12/14 降至 11/14，不能说所有题型都改善。依据包全中率保持不变，必须写的锚点覆盖率仅 0.702，提升不等于清单已完整覆盖答案。", "",
              "加自查组只有 97/120 正确，比普通组少 15 题，平均耗时由 9.97 秒增至 30.20 秒。Q046 的气体数据监护要点由普通组 3/3 变为自查组 2/3；Q094 的考核合格要点由 4/4 变为 3/4，均与清单缺项对应。Q106 普通组命中 2/3，自查组 0/3：自查回答明确只保留行政处罚案例，未回答问题要求的事故情形。", "",
              "这符合“清单漏项后，严格按清单自查反而丢掉正确内容”的风险机制。不过两组初稿是分别生成的，未保存自查组的初稿正文，不能把全部差异单独归因于一次删改动作。自查仍默认关闭。本次没有本地小模型或 Nexent 的新实测，不能证明其严格正确率已超过 0.80。", "",
              "评审阶段遇到 GLM HTTP 429 / 1302（账户速率限制）。保留缓存后改为串行完成两组剩余评分；`pack_judge_trace.py` 仅记录原评分器请求耗时、状态和正文长度，不改模型、请求内容、120 秒超时或评分规则。最后普通组缺项请求耗时 86.1 秒，正常结束；三组最终均为 120 题已评，无缺评。失败重试的评审用量未单独计量，上面的 token 表只统计作答接口返回的 usage。"]
    lines += ["", "### 文件核对", "", "- 依据包：`eval/results/e5-pack-before.json`、`e5-pack-after.json`，后者带逐题计数。", "- 三组作答及元信息：`e5-answers-dsflash-pack*.jsonl`、同名 `.meta.json`。", "- 三组评分：`e5-score-e5-answers-dsflash-pack*.json`；分组聚合：`pack-draft-comparison.json`。", "- 测试：`pack-tests-final.log`；原题库与评分脚本未修改。", "- 复算本文表格：`python -m eval.pack_draft_report`。"]
    doc = ROOT / "docs/问答要点清单.md"
    head = doc.read_text(encoding="utf-8").split("\n## 实测数字", 1)[0]
    doc.write_text(head + "\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({name: {key: r["总体"] for key, r in groups.items()} for name, groups in result.items()}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
