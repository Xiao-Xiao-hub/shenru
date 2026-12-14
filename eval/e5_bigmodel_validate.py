"""独立核对交付文件与逐题评分，不调用模型。"""
import hashlib
import json
import os
from pathlib import Path
import subprocess

from eval.e5_bigmodel_report import GROUPS, METRICS, TYPES

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "eval/results"
NEW = [f"dsflash-{m}" for m in ("closed", "rag", "tools", "pack", "web", "webpack")]
NEW += ["glm53-web", "glm53-webpack"]


def lines(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8-sig").splitlines() if x.strip()]


def aggregates(rows):
    judged = [r for r in rows if r.get("strict") is not None]
    kp = [r for r in judged if r.get("kp_total")]
    answerable = [r for r in rows if r["type"] != "unanswerable"]
    unanswerable = [r for r in rows if r["type"] == "unanswerable"]
    gold = [r for r in answerable if r["gold_anchors_in_graph"]]
    non_temporal = [r for r in answerable if r["type"] != "temporal"]
    out = {"题数": len(rows), "有回答": sum(r["answered"] for r in rows)}
    if judged:
        out.update(已评题数=len(judged), 严格正确率=round(sum(bool(r["strict"]) for r in judged) / len(judged), 3))
    if kp:
        out.update(要点覆盖率=round(sum(r["kp_hit"] / r["kp_total"] for r in kp) / len(kp), 3),
                   出现禁止内容的题数=sum(bool(r["must_not_hit"]) for r in kp))
    if gold:
        out["引用命中率（至少一条标准锚点）"] = round(sum(bool(r["anchors_hit"]) for r in gold) / len(gold), 3)
        out["引用全中率"] = round(sum(r["anchors_hit"] == r["gold_anchors_in_graph"] for r in gold) / len(gold), 3)
    total = sum(r["cited"] + r["cited_unresolved"] for r in answerable)
    if total:
        out["引用可核验率"] = round(sum(r["cited"] for r in answerable) / total, 3)
    total = sum(r["cited"] for r in non_temporal)
    if total:
        out["时效正确率（非 temporal 类）"] = round(sum(r["cited_in_force"] for r in non_temporal) / total, 3)
    if unanswerable:
        out["该拒答的拒答率"] = round(sum(bool(r["refused"]) for r in unanswerable) / len(unanswerable), 3)
    if answerable:
        out["误拒率"] = round(sum(bool(r["refused"]) for r in answerable) / len(answerable), 3)
    seconds = [r["seconds"] for r in rows if r.get("seconds")]
    if seconds:
        out["平均耗时（秒）"] = round(sum(seconds) / len(seconds), 1)
    return out


def main():
    gold = lines(ROOT / "data/eval/e5_qa.jsonl")
    ids = {q["id"] for q in gold}
    result = {"题数": len(ids), "新组": {}, "评分核对": {}, "保留文件": {}, "密钥检查": True, "原方式冒烟": {}}
    for mode in ("closed", "rag", "tools", "pack"):
        old = {r["id"]: r for r in lines(RES / f"e5-answers-glm53-{mode}.jsonl")}
        new = {r["id"]: r for r in lines(RES / f"e5-answers-dsflash-{mode}.jsonl")}
        for q in gold[:3]:
            before, after = old[q["id"]], new[q["id"]]
            assert before.keys() == after.keys(), (mode, q["id"])
            assert isinstance(after["answer"], str) and isinstance(after["seconds"], (float, int))
            assert isinstance(after["tool_calls"], list)
        result["原方式冒烟"][mode] = {"题号": [q["id"] for q in gold[:3]], "与已有文件字段一致": True}
    report = (RES / "e5-大模型对照.md").read_text(encoding="utf-8")
    audit = json.loads((RES / "e5-bigmodel-analysis.json").read_text(encoding="utf-8"))
    total_section = report.split("## 总表", 1)[1].split("## 八类题", 1)[0]
    for name, label in GROUPS:
        ap = RES / f"e5-answers-{name}.jsonl"
        sp = RES / f"e5-score-e5-answers-{name}.json"
        if name in NEW:
            answers = lines(ap)
            assert len(answers) == len(ids) and {a["id"] for a in answers} == ids, name
            assert all(a.get("answer", "").strip() or a.get("error") for a in answers), name
            meta = json.loads(ap.with_suffix(".meta.json").read_text(encoding="utf-8"))
            assert meta["n"] == len(ids), name
            result["新组"][name] = {"题数": len(answers), "失败数": sum(bool(a.get("error")) for a in answers),
                                     "回答sha256": hashlib.sha256(ap.read_bytes()).hexdigest()}
        if not sp.exists():
            assert name == "local-closed", f"缺少评分：{name}"
            continue
        score = json.loads(sp.read_text(encoding="utf-8"))
        assert {r["id"] for r in score["rows"]} == ids and len(score["rows"]) == len(ids), name
        assert all(r.get("strict") is not None for r in score["rows"]), f"仍有未评分题：{name}"
        assert aggregates(score["rows"]) == score["总体"], f"总体不一致：{name}"
        for typ, expected in score["分题型"].items():
            assert aggregates([r for r in score["rows"] if r["type"] == typ]) == expected, (name, typ)
        table_row = next(x for x in total_section.splitlines() if x.startswith(f"| {label} |"))
        cells = [x.strip() for x in table_row.strip("|").split("|")]
        for idx, metric in enumerate(METRICS):
            val = score["总体"].get(metric)
            expected = "未完成" if val is None else (f"{val * 100:.1f}%" if idx < 8 else str(val))
            assert cells[idx + 1] == expected, (name, metric)
        answers = lines(ap)
        calls = [c.get("tool") for a in answers for c in a.get("tool_calls", [])]
        counts = [sum(c in {"regulation_lookup", "cite", "kg_search", "kg_node", "violation_determine"} for c in calls),
                  calls.count("web_search"), calls.count("web_open")]
        assert cells[11:14] == [f"{n / len(answers):.2f}" for n in counts], name
        assert cells[14] == f"{score['总体']['已评题数']}/{score['总体']['题数']}", name
        type_section = report.split("## 八类题的严格正确率", 1)[1].split("## DeepSeek Flash", 1)[0]
        type_row = next(x for x in type_section.splitlines() if x.startswith(f"| {label} |"))
        type_values = [x.strip() for x in type_row.strip("|").split("|")][1:]
        assert type_values == [f"{score['分题型'][t]['严格正确率'] * 100:.1f}%" for t in TYPES], name
        if name.split("-")[0] in ("dsflash", "glm53") and name.split("-")[1] in ("closed", "web", "pack", "webpack"):
            model, mode = name.split("-")
            model_label = "DeepSeek Flash" if model == "dsflash" else "GLM-5.3"
            section = report.split(f"## {model_label} 的 2×2 对照", 1)[1].split("四条边", 1)[0]
            values = next([c.strip() for c in line.strip("|").split("|")] for line in section.splitlines() if f"| {mode} |" in line)
            keys = ["严格正确率", "要点覆盖率", "时效正确率（非 temporal 类）", "引用可核验率"]
            assert values[3:] == [f"{score['总体'][key] * 100:.1f}%" for key in keys], name
        assert audit["组别"][name]["原始评分"] == score, name
        result["评分核对"][name] = {"总体": True, "分题型": True, "报告总表": True,
                                    "工具均数和八类表": True, "未评题数": sum(r.get("strict") is None for r in score["rows"])}
    baseline = json.loads((RES / "e5-bigmodel-baseline.json").read_text(encoding="utf-8"))
    changed = set(subprocess.check_output(["git", "diff", "--name-only", "HEAD"], cwd=ROOT, text=True).splitlines())
    for name in baseline:
        if name == "eval/results/e5-judge-cache.jsonl":
            old = subprocess.check_output(["git", "show", "HEAD:" + name], cwd=ROOT).decode("utf-8").splitlines()
            current = (ROOT / name).read_text(encoding="utf-8").splitlines()
            assert current[:len(old)] == old, "原评审缓存被修改"
        else:
            assert name not in changed, f"受保护文件已更改：{name}"
        result["保留文件"][name] = True
    secrets = [os.environ[k] for k in ("DEEPSEEK_API_KEY", "GLM_API_KEY", "ZHIPUAI_API_KEY") if os.environ.get(k)]
    paths = list(RES.glob("e5-answers-dsflash-*")) + list(RES.glob("e5-answers-glm53-web*"))
    paths += list(RES.glob("e5-bigmodel-*")) + [RES / "e5-大模型对照.md", RES / "e5-judge-cache.jsonl"]
    for path in paths:
        if path.is_file():
            text = path.read_text(encoding="utf-8-sig")
            assert not any(secret in text for secret in secrets), f"文件包含密钥：{path.name}"
    (RES / "e5-bigmodel-validation.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"通过：{len(NEW)} 组新回答、{len(result['评分核对'])} 组评分、{len(result['保留文件'])} 个原文件、总表与密钥检查。")


if __name__ == "__main__":
    main()
