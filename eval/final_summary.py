"""最终检验汇总：把冻结配置在各题集上的三口径成绩汇成一张表。

题集：报告 80 题（原题库里没参与调整的 80 题）、验证集 60 题、盲测 A 56 题、盲测 B 42 题。
口径：原口径（GLM-5.3 单评审）、v2（GLM-5.3 单评审，否定式边界要点按“没作出该推论即满足”判）、
v2 双评审（GLM-5.3 与 DeepSeek Flash 各判一次，不一致的复判；报“一致正确 / 一致题数”和争议数）。

用法：uv run python eval/final_summary.py   （写 eval/results/final/汇总.md 并打印）
"""
from __future__ import annotations

import glob
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FINAL = ROOT / "eval/results/final"
ITER4 = ROOT / "eval/results/iter4"

SETS = [("report80", "报告 80 题"), ("heldout", "验证集 60 题"), ("blinda", "盲测 A 56 题"), ("blindb", "盲测 B 42 题")]
MODELS = [("dsflash", "DeepSeek Flash，直连"), ("glm53", "GLM-5.3，直连"), ("pangu", "华为盘古 openPangu-2.1-Pro（华为云 MaaS），直连"),
          ("local-qwen35", "本地 Qwen3.5 9B，直连"), ("nexent-qwen35-9b", "本地 Qwen3.5 9B，经 Nexent")]
TYPES = ["threshold", "requirement", "temporal", "penalty", "scope", "multi_hop", "case", "unanswerable"]
TYPE_CN = {"threshold": "数值", "requirement": "要求", "temporal": "时间", "penalty": "罚则", "scope": "范围",
           "multi_hop": "多跳", "case": "案例", "unanswerable": "无答案"}


def load(pattern: str) -> dict | None:
    hits = sorted(glob.glob(str(pattern)))
    return json.loads(Path(hits[0]).read_text(encoding="utf-8")) if hits else None


def files(set_key: str, model_key: str) -> tuple[dict | None, dict | None, dict | None]:
    """返回（原口径, v2 单评, v2 双评）三份评分；找不到的为 None。"""
    if set_key == "report80" and model_key in ("pangu", "nexent-qwen35-9b"):
        return report80_from_orig(model_key)
    if set_key == "report80":
        base = {"dsflash": "online/final/deepseek-flash", "glm53": "online/final/glm-5.3",
                "local-qwen35": "local/final/shenru-nexent-qwen35_9b-24k"}.get(model_key)
        if base is None:
            return None, None, None
        d = ITER4 / base / "report80"
        return (load(d / "单评-原口径*.json"), load(d / "单评-v2*.json"), load(d / "双评-v2*.json"))
    if model_key in ("local-qwen35", "nexent-qwen35-9b"):
        nf = ROOT / "eval/results/nexent-final" / f"{model_key}-{set_key}"
        v1 = load(nf / "v1" / "e5-score-*.json")
        dual = load(nf / "v2" / "e5-dual-score-*.json")
        if v1 or dual:
            return v1, dual, dual
    name = f"{set_key}-{model_key}"
    for prefix in (FINAL, FINAL / "nexent"):
        v1 = load(prefix / f"{name}-v1" / "e5-score-*.json")
        dual = load(prefix / f"{name}-v2dual" / "e5-dual-score-*.json")
        if v1 or dual:
            return v1, dual, dual
    return None, None, None


def report80_from_orig(model_key: str) -> tuple[dict | None, dict | None, dict | None]:
    """原题库 120 题的评分里切出报告 80 题（零起始序号不能被 3 整除的题）。"""
    if model_key == "pangu":
        v1, dual = load(FINAL / "orig120-pangu-v1" / "e5-score-*.json"), load(FINAL / "orig120-pangu-v2dual" / "e5-dual-score-*.json")
    else:
        nf = ROOT / "eval/results/nexent-final/nexent-qwen35-9b-final"
        v1, dual = load(nf / "v1" / "e5-score-*.json"), load(nf / "v2" / "e5-dual-score-*.json")
    gold = [json.loads(l)["id"] for l in (ROOT / "data/eval/e5_qa.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    report = {q for i, q in enumerate(gold) if i % 3}
    cut = lambda d: {"rows": [r for r in d["rows"] if r["id"] in report]} if d and d.get("rows") else None
    return cut(v1), cut(dual), None


def strict_count(d: dict | None) -> tuple[int, int] | None:
    if not d:
        return None
    rows = d.get("rows")
    if rows:
        return sum(bool(r.get("strict")) for r in rows), len(rows)
    t = d.get("总体", d)
    n = t.get("题数")
    return (round(t["严格正确率"] * n), n) if n and t.get("严格正确率") is not None else None


def dual_part(d: dict | None) -> str:
    if not d:
        return "—"
    s = (d.get("双评审") or {}).get("总体") or d.get("双评审汇总") or {}
    if not s:
        return "—"
    return f"{s.get('复核一致部分正确题数')}/{s.get('复核一致部分分母')}（争议 {s.get('争议数')}）"


def fmt(c: tuple[int, int] | None) -> str:
    return "—" if not c else f"{c[0]}/{c[1]}（{c[0] / c[1]:.3f}）"


def main() -> None:
    out = ["# 最终检验汇总（冻结配置：规划 + 8500 字）", "",
           "由 `eval/final_summary.py` 从评分文件生成。报告 80 题在冻结后只跑一次；验证集、盲测 A、盲测 B 在冻结后首次使用、只跑一次。",
           "“—”表示这一组还没有结果。", ""]
    for set_key, set_cn in SETS:
        out += [f"## {set_cn}", "", "| 作答方式 | 原口径 | v2 单评 | v2 双评一致部分 |", "|---|---|---|---|"]
        for model_key, model_cn in MODELS:
            v1, v2, dual = files(set_key, model_key)
            out.append(f"| {model_cn} | {fmt(strict_count(v1))} | {fmt(strict_count(v2))} | {dual_part(dual)} |")
        out.append("")
    out += ["## 新题合计（验证集 + 盲测 A + 盲测 B，原口径 / v2）", "", "| 作答方式 | 原口径 | v2 |", "|---|---|---|"]
    for model_key, model_cn in MODELS:
        tot = {"v1": [0, 0], "v2": [0, 0]}
        for set_key in ("heldout", "blinda", "blindb"):
            v1, v2, _ = files(set_key, model_key)
            for k, d in (("v1", v1), ("v2", v2)):
                c = strict_count(d)
                if c:
                    tot[k][0] += c[0]; tot[k][1] += c[1]
        out.append(f"| {model_cn} | {fmt(tuple(tot['v1']) if tot['v1'][1] else None)} | {fmt(tuple(tot['v2']) if tot['v2'][1] else None)} |")
    out += ["", "## 分题型（原口径，新题合计）", "", "| 作答方式 | " + " | ".join(TYPE_CN[t] for t in TYPES) + " |",
            "|---|" + "---|" * len(TYPES)]
    for model_key, model_cn in MODELS:
        agg = {t: [0, 0] for t in TYPES}
        for set_key in ("heldout", "blinda", "blindb"):
            v1, _, _ = files(set_key, model_key)
            for r in (v1 or {}).get("rows", []):
                if r.get("type") in agg:
                    agg[r["type"]][1] += 1; agg[r["type"]][0] += bool(r.get("strict"))
        out.append(f"| {model_cn} | " + " | ".join(f"{a}/{b}" if b else "—" for a, b in agg.values()) + " |")
    text = "\n".join(out) + "\n"
    (FINAL / "汇总.md").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
