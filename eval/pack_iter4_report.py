"""只从分组汇总生成对照表与冻结配置，报告题进入选择函数前即排除。"""

from __future__ import annotations

import argparse
from datetime import datetime

from eval.e5_run import PLAN_SYS
from eval.pack_iter4 import (
    BASES,
    LOCAL,
    OUT,
    ROOT,
    SIZES,
    SPLITS,
    frozen_config,
    git,
    read,
    write,
)

CONFIGS = {
    "iter3": (False, 8500),
    "plan-8500": (True, 8500),
    "wide-16000": (False, 16000),
    **{f"plan-{n}": (True, n) for n in (16000, 24000, 40000)},
}
NAMES = {
    "iter3": "第三轮已有答卷",
    "local-base": "第三轮配置重测",
    "wide-16000": "仅加宽 16000",
    "plan-8500": "仅规划 8500",
    "final": "第四轮冻结配置",
}
MODELS = [*BASES, LOCAL]
LABEL = {MODELS[0]: "DeepSeek Flash", MODELS[1]: "GLM-5.3", LOCAL: "本地 Qwen3.5 9B"}
DEV = {"调参 100": ["tune", "old40"], "内部验证 60": ["internal"]}
KINDS = {
    "case": "案例",
    "requirement": "要求",
    "penalty": "罚则",
    "multi_hop": "多跳",
    "multihop": "多跳",
    "scope": "适用范围",
    "temporal": "时效",
    "numeric": "数值",
    "threshold": "数值",
    "unanswerable": "不可答",
}


def folder(stage, model, split):
    return (
        OUT
        / ("local" if model == LOCAL else "online")
        / stage
        / model.replace(":", "_")
        / split
    )


def _score(path, expected):
    if not path.is_file():
        return None
    overall = read(path)["总体"]
    done = overall["已评题数"]
    if not 0 < done <= expected:
        raise ValueError(f"评分分母非法：{path}")
    return round(overall["严格正确率"] * done), done


def _dual(path, expected):
    if not path.is_file():
        return None
    overall = read(path)["双评审"]["总体"]
    done = overall["一致率分母"]
    if (
        not 0 < done <= expected
        or overall["复核一致部分分母"] + overall["争议数"] != done
    ):
        raise ValueError(f"双评分母非法：{path}")
    return (
        overall["复核一致部分正确题数"],
        overall["复核一致部分分母"],
        overall["争议数"],
        done,
    )


def group(stage, model, splits):
    result = {
        "n": sum(SIZES[split] for split in splits),
        "v1": 0,
        "v1_n": 0,
        "v2": 0,
        "v2_n": 0,
        "agreed": 0,
        "correct": 0,
        "disputes": 0,
        "dual_n": 0,
        "metrics": {},
        "metrics_n": 0,
        "failures": {},
    }
    for split in splits:
        path = folder(stage, model, split)
        n = SIZES[split]
        for key, name in (("v1", "单评-原口径"), ("v2", "单评-v2")):
            scored = _score(path / f"{name}.summary.json", n)
            if scored:
                result[key] += scored[0]
                result[f"{key}_n"] += scored[1]
        dual = _dual(path / "双评-v2.summary.json", n)
        if dual:
            result["correct"] += dual[0]
            result["agreed"] += dual[1]
            result["disputes"] += dual[2]
            result["dual_n"] += dual[3]
        metrics_path = path / "metrics.json"
        if metrics_path.is_file():
            metrics = read(metrics_path)["总体"]
            if metrics["n"] != n:
                raise ValueError(f"运行汇总分母不完整：{metrics_path}")
            result["metrics_n"] += n
            for name, value in metrics.items():
                result["metrics"][name] = result["metrics"].get(name, 0) + value
        v2_path = path / "单评-v2.summary.json"
        if v2_path.is_file():
            for kind, item in read(v2_path).get("分题型", {}).items():
                size = item["题数"]
                misses = size - round(item["严格正确率"] * size)
                result["failures"][kind] = result["failures"].get(kind, 0) + misses
    return result


def old_report(model):
    """复用第三轮归档的原口径和旧双评；第三轮报告没有 v2。"""
    path = (
        ROOT / "eval/results/iter3/online/frozen" / model / "report80" / "summary.json"
    )
    summary = read(path)
    overall = summary["总体"]
    dual = summary["双评审"]["总体"]
    if overall["已评题数"] != 80 or dual["一致率分母"] != 80:
        raise ValueError(f"第三轮报告归档分母不完整：{path}")
    return {
        "n": 80,
        "v1": dual["原口径正确题数"],
        "v1_n": 80,
        "v2": 0,
        "v2_n": 0,
        "correct": dual["复核一致部分正确题数"],
        "agreed": dual["复核一致部分分母"],
        "disputes": dual["争议数"],
        "dual_n": 80,
        "metrics": {
            "n": 80,
            "all": 70,
            "all_anchors": 70,
            "hit": 95,
            "total": 115,
            "seconds": overall["平均耗时（秒）"] * 80,
            "plan_seconds": 0,
            "plan_in": 0,
            "plan_out": 0,
            "usage_missing": 80,
            "input": 0,
        },
        "metrics_n": 80,
        "failures": {},
    }


def freeze():
    path = OUT / "freeze.json"
    if path.exists():
        raise RuntimeError("已有冻结记录")
    default = "plan-8500"
    widened = [
        name for name, (plan, budget) in CONFIGS.items() if plan and budget > 8500
    ]

    def internal_v2(stage, model):
        summary = folder(stage, model, "internal") / "单评-v2.summary.json"
        if not summary.is_file():
            return None
        overall = read(summary)["总体"]
        if overall["已评题数"] != SIZES["internal"]:
            return None
        return round(overall["严格正确率"] * SIZES["internal"])

    baseline = {model: internal_v2(default, model) for model in BASES}
    if any(value is None for value in baseline.values()):
        raise ValueError("plan-8500 的内部验证 v2 评分不完整，不能定档")
    comparisons = {}
    qualified = []
    for stage in widened:
        scores = {model: internal_v2(stage, model) for model in BASES}
        gains = {
            model: None if scores[model] is None else scores[model] - baseline[model]
            for model in BASES
        }
        comparisons[stage] = {
            "内部验证v2正确数": scores,
            "相对plan-8500": gains,
            "两模型均至少多2题": all(
                value is not None and value >= 2 for value in gains.values()
            ),
        }
        if comparisons[stage]["两模型均至少多2题"]:
            qualified.append(stage)
    # 若有多个档位过线，先最大化两模型中较小的增益，再最大化总增益，最后取较小预算。
    best = (
        max(
            qualified,
            key=lambda stage: (
                min(comparisons[stage]["相对plan-8500"].values()),
                sum(comparisons[stage]["相对plan-8500"].values()),
                -CONFIGS[stage][1],
            ),
        )
        if qualified
        else default
    )
    plan, budget = CONFIGS[best]
    selected = {model: {"plan": plan, "budget": budget} for model in BASES}
    selected[LOCAL] = {"plan": True, "budget": 8500}
    stages = {model: best for model in BASES}
    write(
        path,
        {
            "模型": selected,
            "在线入选阶段": stages,
            "配置选择依据": "默认两种在线模型均使用规划 + 8500 字；只有同一个规划加宽档在内部验证 60 题的 v2 单评上，"
            "对两种在线模型都比规划 + 8500 字至少多对 2 题时才共同改用该档。缺失或分母不完整视为没有优势。",
            "在线加宽档比较": comparisons,
            "代码提交": git("rev-parse", "HEAD"),
            "时间": datetime.now().astimezone().isoformat(),
            "规划提示": PLAN_SYS,
            "本地配置依据": "任务指定第二组带规划，保留默认 8500 字。",
        },
    )
    print(selected)


def row(label, r):
    m = r["metrics"]
    n = r["n"]

    def score(key):
        done = r[f"{key}_n"]
        return (
            f"{r[key]}/{done}"
            if done == n
            else (f"待补（已有 {r[key]}/{done}）" if done else "未评")
        )

    dual = (
        f"{r['correct']}/{r['agreed']}"
        if r["dual_n"] == n
        else (f"待补（已有 {r['correct']}/{r['agreed']}）" if r["dual_n"] else "未评")
    )
    disputes = str(r["disputes"]) if r["dual_n"] == n else "—"
    if r["metrics_n"] != n:
        coverage = ["未归档"] * 7
    else:
        input_tokens = (
            f"{m['input'] / n:.1f}"
            if not m["usage_missing"]
            else (
                "未归档"
                if m["usage_missing"] == n
                else f"有 {m['usage_missing']} 个请求缺报"
            )
        )
        coverage = [
            f"{m['all']}/{n}",
            f"{m['all_anchors']}/{n}",
            f"{m['hit']}/{max(m['total'], 1)}",
            f"{m['seconds'] / n:.2f}",
            input_tokens,
            f"{m['plan_seconds'] / n:.2f}",
            f"{m['plan_in'] / n:.1f} / {m['plan_out'] / n:.1f}",
        ]
    return (
        f"| {label} | {score('v1')} | {score('v2')} | {dual} | {disputes} | "
        + " | ".join(coverage)
        + " |"
    )


def acceptance():
    config = frozen_config()
    pending = []
    answer_count = 0
    groups = 0

    def lines(path):
        if not path.is_file():
            raise ValueError(f"缺少答卷：{path}")
        with path.open(encoding="utf-8-sig") as src:
            return sum(bool(line.strip()) for line in src)

    def verify_run(stage, model, split, plan=None, budget=None):
        nonlocal answer_count, groups
        dest = folder(stage, model, split)
        expected = SIZES[split]
        if lines(dest / "answers.jsonl") != expected:
            raise ValueError(f"答卷分母不完整：{dest}")
        metrics = read(dest / "metrics.json")["总体"]
        if metrics["n"] != expected:
            raise ValueError(f"运行汇总分母不完整：{dest}")
        if plan is not None:
            manifest = read(dest / "run-config.json")
            if manifest["plan"] != plan or manifest["budget"] != budget:
                raise ValueError(f"答卷参数与定档不一致：{dest}")
        answer_count += expected
        groups += 1

    def verify_manifest(path, plan, budget):
        manifest = read(path)
        if manifest["plan"] != plan or manifest["budget"] != budget:
            raise ValueError(f"答卷参数与定档不一致：{path}")

    # 开发阶段：答卷和运行汇总必须齐全；定档后主动取消的开发评分允许缺失并如实列入待补。
    for model in BASES:
        for stage, (plan, budget) in CONFIGS.items():
            for split in SPLITS[:3]:
                verify_run(
                    stage, model, split, None if stage == "iter3" else plan, budget
                )
                r = group(stage, model, [split])
                for key, title in (
                    ("v1_n", "原口径"),
                    ("v2_n", "v2"),
                    ("dual_n", "v2双评"),
                ):
                    if not r[key]:
                        pending.append(
                            f"开发评分已取消：{stage}/{model}/{split}/{title}"
                        )

    # 第三轮报告只复用已归档的原口径与当时双评，不新做 v2。
    for model in BASES:
        old_answers = (
            ROOT / "eval/results/iter3/online/frozen" / model / "report80/answers.jsonl"
        )
        if lines(old_answers) != 80:
            raise ValueError(f"第三轮报告答卷分母不完整：{old_answers}")
        old_report(model)
        answer_count += 80
        groups += 1
        pending.append(f"历史未测且不补跑：iter3/{model}/report80/v2")

    # 本轮报告以 v2 单评和 Flash 双评为验收门槛；原口径若受 GLM 限流可待补。
    for model in BASES:
        item = config["模型"][model]
        verify_run("final", model, "report80", item["plan"], item["budget"])
        r = group("final", model, ["report80"])
        if r["v2_n"] != 80 or r["dual_n"] != 80:
            raise ValueError(f"冻结报告 v2 或双评不完整：{model}")
        if r["v1_n"] != 80:
            pending.append(f"原口径受限流待补：final/{model}/report80")

    # 本地开发只做原口径与 v2 单评，不要求双评；两组报告都要求 v2 + Flash 双评。
    for stage in ("local-base", "final"):
        plan = stage == "final"
        local_root = folder(stage, LOCAL, "tune").parent
        verify_manifest(local_root / "e5_qa/run-config.json", plan, 8500)
        verify_manifest(local_root / "e5_qa_dev2/run-config.json", plan, 8500)
        for split in SPLITS:
            verify_run(stage, LOCAL, split)
            r = group(stage, LOCAL, [split])
            if split == "report80":
                if r["v2_n"] != 80 or r["dual_n"] != 80:
                    raise ValueError(f"本地报告 v2 或双评不完整：{stage}")
                if r["v1_n"] != 80:
                    pending.append(f"原口径受限流待补：{stage}/{LOCAL}/report80")
            elif r["v1_n"] != r["n"] or r["v2_n"] != r["n"]:
                raise ValueError(f"本地开发单评不完整：{stage}/{split}")
    if git(
        "diff", "c7a7376", "--", "data/eval/e5_qa.jsonl", "data/eval/e5_qa_dev2.jsonl"
    ):
        raise ValueError("题库与起点不一致")
    write(
        OUT / "acceptance.json",
        {
            "已核验答卷题次": answer_count,
            "完整子集组数": groups,
            "允许缺失或无需补跑": pending,
            "报告与内部核验边界": "只读取答卷行数、run-config、metrics 和评分 summary，不读取逐题评分或题面。",
            "冻结提交": git(
                "log", "-1", "--format=%H", "--", "eval/results/iter4/freeze.json"
            ),
            "实现与冻结一致": True,
            "两份使用题库与起点一致": True,
        },
    )


def document():
    config = frozen_config()
    lines = [
        "## 第四轮",
        "",
        (
            "本轮在冻结前只使用调参 100 题与内部验证 60 题。内部验证与报告阶段只读取汇总，"
            "不读取逐题评分或题面；报告题不参与选档。原口径与 v2 单评均由 GLM-5.3 完成。"
            "双评列为双方最终一致部分的正确数／一致题数，争议另列。新报告复核使用 DeepSeek Flash；"
            "第三轮报告直接复用当时归档的原口径和旧复核，不重新评测，其 v2 明确记为未评。"
        ),
        "",
        "### 检索规划、字符预算与评审口径",
        "",
        (
            "同一作答模型在工具调用前只读问题作一次规划。解析无效时沿用原问题。"
            "各检索点沿用融合检索与日期过滤，优先追加规范性条款。原包已满时只保留能容纳的完整条目。"
            "宽包使用更深的相关度排名与文档层级邻接，把增加的依据放入可以补充。"
        ),
        "",
        f"> {PLAN_SYS}",
        "",
        (
            "本轮使用一版正式规划提示。v2 只修改否定式边界的语义判定。"
            "单评、双方初判及分歧复判各有独立缓存。其他要点沿用原规则。"
            "详细裁定见[变更记录](../data/eval/变更记录.md)。"
        ),
        "",
        "### 在线消融与宽度对比",
        "",
    ]

    def table():
        lines.extend(
            [
                "| 模型、配置、子集 | 原口径 | v2 | 双评一致部分 | 争议 | 依据全中 | 标准锚点全中 | 必须写覆盖 | 每题秒数 | 每题输入 token | 每题规划秒数 | 每题规划输入／输出 token |",
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )

    def stage_name(stage):
        plan, budget = CONFIGS[stage]
        return NAMES.get(stage, f"{'规划＋' if plan else '不规划，'}{budget}")

    table()
    for model in BASES:
        for stage in CONFIGS:
            for part, splits in DEV.items():
                lines.append(
                    row(
                        f"{LABEL[model]}，{stage_name(stage)}，{part}",
                        group(stage, model, splits),
                    )
                )
    lines.extend(
        [
            "",
            (
                "开发档位未完成的 v2 或双评是定档后主动取消的评分，表中保留已有原口径、"
                "覆盖、耗时与 token，并标为未评，不把缺项当成零分。定档只比较内部验证 v2："
                "默认规划＋8500 字；同一规划加宽档只有对两种在线模型都至少多对 2 题才升级，"
                "缺数字视为没有优势。"
            ),
            "",
        ]
    )
    for model in BASES:
        base = group("plan-8500", model, ["internal"])
        for stage in ("plan-16000", "plan-24000", "plan-40000"):
            candidate = group(stage, model, ["internal"])
            diff = (
                candidate["v2"] - base["v2"]
                if candidate["v2_n"] == base["v2_n"] == 60
                else None
            )
            coverage = candidate["metrics"]["all"] - base["metrics"]["all"]
            lines.append(
                f"- {LABEL[model]}，{stage_name(stage)}：内部验证 v2 "
                f"{f'{diff:+d}/60' if diff is not None else '未评'}；依据全中题数变化 {coverage:+d}/60。"
            )
    selected = config["在线入选阶段"]
    lines.extend(
        [
            "",
            "定档结果："
            + "；".join(
                f"{LABEL[model]} 使用 {stage_name(selected[model])}" for model in BASES
            )
            + "。",
            "",
            "### 只换评分口径",
            "",
            "以下开发对照使用第三轮保存的同一份回答，原口径直接复用已归档判定。",
            "",
        ]
    )
    table()
    for model in BASES:
        for part, splits in DEV.items():
            lines.append(row(f"{LABEL[model]}，{part}", group("iter3", model, splits)))
    lines.extend(
        [
            "",
            "### 本地两组与冻结报告",
            "",
            (
                "本地使用 24576 上下文、低推理强度和单次最多 4096 输出 token。"
                "本地开发子集只做原口径与 v2 单评，不做双评；本地基线报告与本轮冻结报告使用"
                " DeepSeek Flash 参与双评。"
            ),
            "",
        ]
    )
    table()
    for stage in ("local-base", "final"):
        for part, splits in DEV.items():
            lines.append(
                row(f"本地，{NAMES[stage]}，{part}", group(stage, LOCAL, splits))
            )
    lines.extend(
        [
            "",
            (
                "报告表把第三轮归档与第四轮冻结结果并排。第三轮报告 v2 没有做且不补跑；"
                "其原口径和旧双评直接复用，原问快照依据全中 70/80、必须写覆盖 95/115。"
                "第四轮报告优先完成 v2 与新双评；若 GLM 原口径因限流未完成，显示为待补。"
            ),
            "",
        ]
    )
    table()
    for model in BASES:
        lines.append(row(f"{LABEL[model]}，第三轮冻结配置，报告 80", old_report(model)))
        lines.append(
            row(
                f"{LABEL[model]}，第四轮冻结配置，报告 80",
                group("final", model, ["report80"]),
            )
        )
    for stage in ("local-base", "final"):
        lines.append(
            row(
                f"{LABEL[LOCAL]}，{NAMES[stage]}，报告 80",
                group(stage, LOCAL, ["report80"]),
            )
        )
    freeze_id = git("log", "-1", "--format=%H", "--", "eval/results/iter4/freeze.json")
    lines.extend(["", f"冻结提交 `{freeze_id}`。", ""])
    for model, item in config["模型"].items():
        lines.append(
            f"- {LABEL[model]}，{'开启' if item['plan'] else '关闭'}规划，{item['budget']} 字。"
        )
    lines.extend(["", "### 泛化结果与未解决的题型", ""])
    for model in MODELS:
        r = group("final", model, ["report80"])
        fails = "、".join(
            f"{KINDS.get(k, k)} {v} 题" for k, v in sorted(r["failures"].items()) if v
        )
        target = 0.90 if model == LOCAL else 0.98
        v2 = r["v2"] / 80
        original = f"{r['v1']}/80" if r["v1_n"] == 80 else "待补"
        lines.append(
            f"- {LABEL[model]} 原口径 {original}，v2 单评 {r['v2']}/80（{v2:.4f}），"
            f"v2 {'达到' if v2 >= target else '低于'} {target:.2f} 目标。"
            f"v2 汇总中的失分题型为{fails or '零题'}。"
        )
    lines.extend(
        [
            "",
            (
                "失分题型只由评分 summary 的分题型计数汇总，不读取报告逐题判定。"
                "各模型选档仅依赖调参与内部验证，报告题只测一轮。独立验证集留待后续单独使用。"
                "原始记录见[第四轮结果](../eval/results/iter4/)。"
            ),
        ]
    )
    lines.extend(
        [
            "",
            (
                "DeepSeek Flash 的 16000 字规划组曾遇 Windows 文件写入冲突，"
                "内部验证保留已有 55 条，续跑补齐剩余 5 条。作答器此后按组持有文件句柄，每条完成后刷新。"
                "冻结前完整测试见[测试日志](../eval/results/iter4/freeze-tests.log)，"
                "答卷与评分分母、题库版本及待补项见[验收记录](../eval/results/iter4/acceptance.json)。"
            ),
        ]
    )
    path = ROOT / "docs/问答改进记录.md"
    marker = b"<!-- iter4-progress -->"
    before, found, _ = path.read_bytes().partition(marker)
    if not found:
        raise ValueError("第四轮进度段未找到，拒绝覆盖历史记录")
    path.write_bytes(before + ("\n".join(lines) + "\n").encode("utf-8"))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["freeze", "document", "acceptance"])
    args = ap.parse_args()
    {"freeze": freeze, "document": document, "acceptance": acceptance}[args.action]()
