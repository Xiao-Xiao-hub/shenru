"""E6：抽取完成后才载入金标；实测、断点与逐条评测证据均落盘。"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from urllib.parse import urlsplit
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import yaml

from shenru.assets.normparse import normalize_pdf_text, parse_gb, parse_statute
from shenru.llm.client import LLMClient
from shenru.onto.extract import extract_candidate, identify, normalize_subject
from shenru.reason.check import evaluate_obligation, prepare_facts
from shenru.reason.expr import Evaluator

SEED = ROOT / "data/seed"
EVAL_FIELDS = ("modality", "element", "subject", "verify", "severity")
DOCS = {
    "gb46768": ("GB46768-2025", "gb46768-2025.pdftext.txt", "gb", "作业单位"),
    "mem13": ("MEM13-2023", "norms/MEM13-2023.md", "statute", "工贸企业"),
}


def read_yaml(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8-sig"))


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def fraction(numerator: int, denominator: int) -> dict[str, Any]:
    return {"correct": numerator, "total": denominator,
            "rate": numerator / denominator if denominator else None}


def identification_metrics(candidates: list[dict], gold: list[dict]) -> dict[str, Any]:
    predicted = {c["clause"] for c in candidates}
    expected = {g["clause"] for g in gold}
    tp = len(predicted & expected)
    p, r = tp / len(predicted) if predicted else 0, tp / len(expected) if expected else 0
    return {"precision": p, "recall": r, "f1": 2*p*r/(p+r) if p+r else 0,
            "true_positive": tp, "predicted": len(predicted), "gold_unique_clauses": len(expected),
            "gold_obligations": len(gold), "missed": sorted(expected - predicted),
            "extra": sorted(predicted - expected)}


def field_metrics(candidates: list[dict], gold: list[dict], ontology: dict) -> tuple[dict, list[dict]]:
    by_clause = {c["clause"]: c for c in candidates}
    rows, totals = [], {m: {f: {"correct": 0, "covered": 0} for f in EVAL_FIELDS}
                        for m in ("rule", "llm", "consensus")}
    def norm(field, value):
        return normalize_subject(value, ontology) if field == "subject" else value
    for g in gold:
        c = by_clause.get(g["clause"])
        if c is None:
            continue
        variants = {m: {f: c[m].get(f) for f in EVAL_FIELDS} for m in ("rule", "llm")}
        variants["consensus"] = {f: variants["llm"][f] if variants["llm"][f] and
            norm(f, variants["rule"][f]) == norm(f, variants["llm"][f]) else None for f in EVAL_FIELDS}
        correct = {}
        for mode, fields in variants.items():
            correct[mode] = {}
            for field, value in fields.items():
                equal = value is not None and norm(field, value) == norm(field, g[field])
                correct[mode][field] = equal
                totals[mode][field]["correct"] += equal
                totals[mode][field]["covered"] += value is not None
        primary = {f: norm(f, c.get(f)) == norm(f, g[f]) for f in EVAL_FIELDS}
        rows.append({"clause": g["clause"], "id_suffix": g.get("id_suffix"), "kind": g.get("kind", "norm"),
                     "gold": {f: g[f] for f in EVAL_FIELDS},
                     "normalized_gold": {f: norm(f, g[f]) for f in EVAL_FIELDS},
                     "predictions": variants, "correct": correct,
                     "primary_all_correct": all(primary.values()), "queue": c["queue"]})
    metrics = {}
    for mode, fields in totals.items():
        metrics[mode] = {f: {**fraction(d["correct"], len(rows)), "covered": d["covered"],
                            "coverage": d["covered"] / len(rows) if rows else None,
                            "selective_accuracy": d["correct"] / d["covered"] if d["covered"] else None}
                         for f, d in fields.items()}
        metrics[mode]["micro"] = fraction(sum(d["correct"] for d in fields.values()), len(rows)*len(EVAL_FIELDS))
        metrics[mode]["all_fields"] = fraction(sum(all(r["correct"][mode].values()) for r in rows), len(rows))
    return metrics, rows


def confidence_metrics(candidates: list[dict], gold: list[dict], rows: list[dict]) -> dict:
    clauses = {g["clause"] for g in gold}
    queues = {}
    for queue in ("batch", "review"):
        matched = [r for r in rows if r["queue"] == queue]
        extras = sum(c["queue"] == queue and c["clause"] not in clauses for c in candidates)
        queues[queue] = {**fraction(sum(r["primary_all_correct"] for r in matched), len(matched)+extras),
                         "candidate_count": sum(c["queue"] == queue for c in candidates),
                         "matched_gold_rows": len(matched), "false_positive_candidates": extras}
    # 一次 edit 只能设置一组五字段，不能把同一候选拆成互相冲突的多条义务。
    review_groups: dict[str, Counter] = defaultdict(Counter)
    for row in rows:
        if row["queue"] == "review":
            fields = row.get("normalized_gold", row["gold"])
            review_groups[row["clause"]][tuple(fields[f] for f in EVAL_FIELDS)] += 1
    repairable = sum(max(groups.values()) for groups in review_groups.values())
    fixed = queues["batch"]["correct"] + repairable
    split_upper_bound = queues["batch"]["correct"] + queues["review"]["matched_gold_rows"]
    remaining_extras = queues["batch"]["false_positive_candidates"]
    return {"queues": queues,
            "manual_review_share": queues["review"]["candidate_count"] / len(candidates) if candidates else 0,
            "after_low_review_on_detected": fraction(fixed, len(rows)+remaining_extras),
            "after_low_review_end_to_end": fraction(fixed, len(gold)+remaining_extras),
            "after_low_review_split_upper_bound": fraction(split_upper_bound, len(gold)+remaining_extras),
            "repairable_low_review_gold_rows": repairable,
            "missed_gold_rows": len(gold)-len(rows),
            "assumption": "人工只修正低置信候选的五个字段并驳回低置信误报；每条候选只允许一次 edit，不拆分，同条款取相同五字段的最大金标组。未检出及无法同时满足的金标义务仍算错误。split_upper_bound 另假定可拆分。批量确认也需人工，不计逐条审阅。"}


def test_jobs(base: dict) -> list[dict]:
    """构造互相独立的单缺陷变体；保留修改路径和值供复现。"""
    changes = [
        ("审批未签字", "permit.approver.signed", False),
        ("审批未批准", "permit.approver.approved", False),
        ("未指定监护人", "permit.attendant", ""),
        ("未进行交底", "briefing.exists", False),
        ("交底签字不全", "briefing.signed_all", False),
        ("未做设备检查", "equipment.pre_check", False),
        ("照明电压过高", "equipment.lighting_voltage", 220),
        ("未隔离", "isolation.done", False),
        ("未清理残留物", "cleaning.done", False),
        ("使用纯氧通风", "ventilation.medium", "纯氧"),
        ("未持续通风", "ventilation.continuous", False),
        ("缺少个体防护", "ppe.items", []),
        ("再次检测缺氧", "gas.recheck.0.O2", 16),
        ("再次检测可燃气超限", "gas.recheck.0.LEL", 30),
        ("再次检测硫化氢超限", "gas.recheck.0.H2S", 50),
        ("未全部撤出", "completion.check.all_out", False),
    ]
    jobs = [{"name": "原始示例", "facts": copy.deepcopy(base), "mutation": None}]
    for name, path, value in changes:
        facts = copy.deepcopy(base)
        parts = path.split(".")
        target = facts
        for part in parts[:-1]:
            target = target[int(part)] if isinstance(target, list) else target[part]
        target[parts[-1]] = value
        jobs.append({"name": name, "facts": facts, "mutation": {"path": path, "value": value}})
    return jobs


def has_expression(value: Any) -> bool:
    """纯空白与 null 都没有提供核查建议，不能按引擎的空表达式 True 计分。"""
    return isinstance(value, str) and bool(value.strip())


def expression_metrics(candidates: list[dict], gold_data: dict, jobs: list[dict]) -> dict:
    by_clause = {c["clause"]: c for c in candidates}
    eligible = [c for c in candidates if c["verify"] != "onsite"]
    attempted = [c for c in eligible if c.get("expression", {}).get("attempts")]
    first_syntax = sum(c["expression"]["attempts"][0]["syntax_valid"] for c in attempted)
    first_paths = sum(c["expression"]["attempts"][0]["paths_valid"] for c in attempted)
    usable = sum(has_expression(c.get("check")) for c in eligible)
    signatures = []
    for g in gold_data["obligations"]:
        if not has_expression(g.get("check")):
            continue
        c = by_clause.get(g["clause"])
        if c is None:
            continue
        record = {"clause": g["clause"], "id_suffix": g.get("id_suffix"),
                  "suggested": has_expression(c.get("check")), "gold_check": g["check"],
                  "suggested_check": c.get("check"), "check_states": [], "engine_states": [], "errors": []}
        for job in jobs:
            facts = prepare_facts(job["facts"], gold_data.get("derive"), gold_data.get("tables"))
            ev = Evaluator(facts, gold_data.get("tables"))
            gold_value = ev.eval(g["check"]).value
            gold_status = evaluate_obligation(g, ev)[0]
            try:
                suggested_value = ev.eval(c["check"]).value if record["suggested"] else "未建议"
                # 固定 claim，单独检验建议表达式与适用条件的影响。
                suggested_status = evaluate_obligation({**g, "check": c.get("check") if record["suggested"] else None,
                                                        "applies_when": c.get("applies_when")}, ev)[0]
            except (ValueError, TypeError, IndexError, KeyError, ArithmeticError) as exc:
                suggested_value, suggested_status = "求值错误", "求值错误"
                record["errors"].append({"job": job["name"], "error": f"{type(exc).__name__}: {exc}"})
            record["check_states"].append({"job": job["name"], "gold": gold_value, "suggested": suggested_value})
            record["engine_states"].append({"job": job["name"], "gold": gold_status, "suggested": suggested_status})
        record["behavior_equal"] = record["suggested"] and all(x["gold"] == x["suggested"] for x in record["check_states"])
        record["engine_equal"] = record["suggested"] and all(x["gold"] == x["suggested"] for x in record["engine_states"])
        record["gold_changes_across_jobs"] = len({x["gold"] for x in record["check_states"]}) > 1
        signatures.append(record)
    attempted_final = [c.get("expression", {}) for c in eligible]
    correct = sum(r["behavior_equal"] for r in signatures)
    supported = sum(r["suggested"] for r in signatures)
    gold_check_count = sum(has_expression(g.get("check")) for g in gold_data["obligations"])
    engine_correct = sum(r["engine_equal"] for r in signatures)
    return {"eligible_candidates": len(eligible), "first_syntax": fraction(first_syntax, len(eligible)),
            "first_paths": fraction(first_paths, len(eligible)), "api_answered": len(attempted),
            "final_syntax": fraction(sum(x.get("syntax_valid", False) for x in attempted_final), len(eligible)),
            "final_paths": fraction(sum(x.get("paths_valid", False) for x in attempted_final), len(eligible)),
            "usable": fraction(usable, len(eligible)),
            "behavior": fraction(correct, len(signatures)),
            "behavior_among_suggested": fraction(correct, supported),
            "behavior_end_to_end": fraction(correct, gold_check_count),
            "engine_behavior": fraction(engine_correct, len(signatures)),
            "engine_behavior_end_to_end": fraction(engine_correct, gold_check_count),
            "informative_rows": sum(r["gold_changes_across_jobs"] for r in signatures),
            "test_job_count": len(jobs), "details": signatures}


def ollama_root(client: LLMClient) -> str | None:
    """允许同机独立端口，避免与其他实验互相卸载模型。"""
    if client.backend != "ollama":
        return None
    return client.base_url.removesuffix("/v1") if urlsplit(client.base_url).hostname in {"127.0.0.1", "localhost", "::1"} else None


class Resources:
    """采样整卡显存与 Ollama 对该模型报告的分配量，两者明确分开。"""
    def __init__(self, client: LLMClient):
        self.client, self.samples = client, []
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def sample(self):
        row: dict[str, Any] = {"time": time.time()}
        try:
            flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
            gpu = subprocess.check_output(["nvidia-smi", "--query-gpu=name,memory.used,memory.total", "--format=csv,noheader,nounits"],
                                          text=True, timeout=10, **flags).strip().splitlines()[0].split(",")
            row.update(gpu=gpu[0].strip(), gpu_used_mib=int(gpu[1]), gpu_total_mib=int(gpu[2]))
            if root := ollama_root(self.client):
                with urllib.request.urlopen(root + "/api/ps", timeout=5) as response:
                    loaded = json.load(response)["models"]
                row["loaded_models"] = [x["name"] for x in loaded]
                row["model_vram_bytes"] = next((x["size_vram"] for x in loaded if x["name"] == self.client.model), None)
        except Exception as exc:
            row["error"] = type(exc).__name__
        self.samples.append(row)

    def run(self):
        while not self.stop.is_set():
            self.sample()
            self.stop.wait(5)


def source_hashes() -> dict[str, str]:
    paths = [ROOT / p for p in ("shenru/llm/client.py", "shenru/llm/backend.py", "shenru/onto/extract.py", "shenru/onto/expr_suggest.py",
                                "shenru/assets/normparse.py",
                                "data/seed/ontology.yaml", "data/seed/job_facts.schema.yaml")]
    return {str(p.relative_to(ROOT)).replace("\\", "/"): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}


def model_metadata(client: LLMClient) -> dict:
    root = ollama_root(client)
    if root is None:
        return {"quantization": None, "note": "远程服务未披露量化与显存；本机显存不代表服务端显存"}
    try:
        req = urllib.request.Request(root + "/api/show", json.dumps({"model": client.model}).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as response:
            data = json.load(response)
        return {"quantization": data["details"]["quantization_level"], "parameter_size": data["details"]["parameter_size"]}
    except Exception as exc:
        return {"quantization": None, "error": type(exc).__name__}


def run_document(name: str, client: LLMClient, out: Path, backend: str, expressions: bool) -> Path:
    doc, source, parser, default_subject = DOCS[name]
    ontology, schema = read_yaml(SEED / "ontology.yaml"), read_yaml(SEED / "job_facts.schema.yaml")
    raw = (SEED / source).read_text(encoding="utf-8-sig")
    clauses = (parse_gb(normalize_pdf_text(raw, "GB46768—2025"), doc) if parser == "gb" else parse_statute(raw, doc))
    units = identify(clauses)
    hashes = source_hashes() | {source: hashlib.sha256(raw.encode()).hexdigest()}
    tag = re.sub(r"[^\w.-]", "_", client.model)
    # 同一地址和模型名可切换后端；不同请求格式使用独立断点。
    key = hashlib.sha256(json.dumps([client.backend, doc, client.base_url, client.model, hashes, expressions, client.schema_mode,
                                    client.reasoning_effort, client.extra_body], sort_keys=True).encode()).hexdigest()[:16]
    checkpoint = out / "checkpoints" / f"{name}-{tag}-{key}.json"
    state = json.loads(checkpoint.read_text(encoding="utf-8")) if checkpoint.exists() else {
        "started": time.strftime("%Y%m%d-%H%M%S"), "candidates": [], "calls": [], "samples": [], "elapsed": 0}
    monitor = Resources(client)
    monitor.thread.start()
    start, call_offset = time.perf_counter(), len(client.calls)
    previous = len(state["candidates"])
    try:
        for number, unit in enumerate(units[previous:], previous+1):
            before = time.perf_counter()
            row = extract_candidate(unit, ontology, doc=doc, client=client, default_subject=default_subject,
                                    expressions=expressions, fact_schema=schema)
            row["seconds"] = time.perf_counter() - before
            state["candidates"].append(row)
            state["calls"].extend(client.calls[call_offset:])
            call_offset = len(client.calls)
            write_json(checkpoint, {**state, "samples": state["samples"]+monitor.samples,
                                    "elapsed": state["elapsed"]+time.perf_counter()-start})
            print(f"{backend} {doc}：{number}/{len(units)} {unit['clause']}，{row['queue']}，{row['seconds']:.1f} 秒", flush=True)
    finally:
        monitor.stop.set()
        monitor.thread.join(timeout=20)
    state["samples"] += monitor.samples
    state["elapsed"] += time.perf_counter()-start
    write_json(checkpoint, state)
    # 边界：全部抽取完成后才首次载入本文件金标，绝不向抽取器传递。
    gold = read_yaml(SEED / f"obligations.{name}.yaml")
    candidates = state["candidates"]
    fields, field_rows = field_metrics(candidates, gold["obligations"], ontology)
    jobs = test_jobs(read_yaml(SEED / "sample_jobs/sewage-ok.yaml")["facts"])
    calls = state["calls"]
    live = [c for c in calls if not c["cache_hit"]]
    vram = [s["model_vram_bytes"] for s in state["samples"] if s.get("model_vram_bytes") is not None]
    gpu = [s["gpu_used_mib"] for s in state["samples"] if "gpu_used_mib" in s]
    report = {"status": "实测完成", "document": doc, "backend": backend, "model": client.model,
              "started": state["started"], "finished": time.strftime("%Y-%m-%d %H:%M:%S%z"),
              "source_hashes": hashes, "scoring_source_sha256": scoring_source_hash(),
              "recovery": state.get("recovery", []), "resumed_candidates": previous,
              "rule_tuning_rounds_after_gb_errors": 0,
              "config": {"llm_backend": client.backend if backend == "local" else "reference",
                         "expressions": expressions, "temperature": 0, "reasoning_effort": client.reasoning_effort,
                          "schema_mode": client.schema_mode, "extra_body": client.extra_body, "base_url": client.base_url,
                          "request_timeout_seconds": client.timeout,
                          "few_shot_source": "DB11/T 852—2019", "few_shot_count": 5},
              "identification": identification_metrics(candidates, gold["obligations"]), "fields": fields,
              "confidence": confidence_metrics(candidates, gold["obligations"], field_rows),
              "expressions": expression_metrics(candidates, gold, jobs) if expressions else {"status": "未启用"},
              "resources": {"model": client.model, **model_metadata(client), "wall_seconds": state["elapsed"],
                "mean_seconds_per_candidate": sum(c["seconds"] for c in candidates)/len(candidates) if candidates else None,
                "mean_seconds_per_input_clause": state["elapsed"]/len(clauses), "input_clause_count": len(clauses),
                "total_tokens": sum(c["total_tokens"] or 0 for c in live), "calls": len(calls),
                "cache_hits": len(calls)-len(live), "usage_missing_calls": sum(c["total_tokens"] is None for c in live),
                "failed_calls": sum(bool(c["error"]) for c in calls),
                "model_vram_peak_mib": max(vram)/1024**2 if vram else None,
                "gpu_total_used_peak_mib": max(gpu) if gpu else None, "samples": state["samples"]},
              "candidate_count": len(candidates), "candidates": candidates, "field_details": field_rows,
              "test_jobs": jobs, "calls": calls,
              "alignment": "按条款号精确匹配，同条款多条金标分别与同一个候选比较；不挑最优匹配。识别按唯一条款号，字段按匹配金标条目。",
              "gold_kind_counts": dict(__import__('collections').Counter(g.get("kind", "norm") for g in gold["obligations"]))}
    path = out / f"e6-{name}-{tag}-{state['started']}.json"
    write_json(path, report)
    (out / f"candidates-{name}-{tag}.yaml").write_text(yaml.safe_dump({"doc": doc, "obligations": candidates}, allow_unicode=True, sort_keys=False), encoding="utf-8")
    print(f"结果已写入 {path}", flush=True)
    return path


def pct(value):
    return "未测" if value is None else f"{value*100:.2f}%"


def metric_with_count(metric: dict) -> str:
    """汇总中同时给正确数与分母，避免把条件指标误读为端到端结果。"""
    if "total" not in metric:
        return "未测"
    return f"{pct(metric['rate'])}（{metric['correct']}/{metric['total']}）"


def summarize(out: Path) -> None:
    reports = [(p, json.loads(p.read_text(encoding="utf-8"))) for p in sorted(out.glob("e6-*.json"))
               if not p.name.startswith("e6-preflight-")]
    lines = ["# E6 实测汇总", "", "由 e6_extract.py 从结果 JSON 自动生成；不修改抽取规则。", "",
             "字段顺序：情态 / 环节 / 主体 / 核验方式 / 严重程度。一致法拒答计错，另在 JSON 报覆盖率与已作答正确率。", "",
             "check 匹配行为率仅比较已匹配义务的 check；端到端引擎率同时核对适用条件，分母为全部有 check 的金标义务，漏检和空建议均计错。", "",
             "| 文件 / 模型 | 识别F1 | 仅规则五字段 | 仅模型五字段 | 一致法五字段 | 逐条人工占比 | 修正后整体 | check 匹配行为率 | 端到端引擎率 | 秒/候选 | 模型显存MiB |",
             "|---|---:|---|---|---|---:|---:|---:|---:|---:|---:|"]
    for path, r in reports:
        if r["status"] != "实测完成":
            lines += [f"", f"{r.get('backend')}：未测，{r.get('reason')}。证据：[{path.name}]({path.name})"]
            continue
        field_strings = [" / ".join(pct(r["fields"][m][f]["rate"]) for f in EVAL_FIELDS) for m in ("rule", "llm", "consensus")]
        lines.append(f"| {r['document']} / {r['model']} | {pct(r['identification']['f1'])} | " + " | ".join(field_strings) +
            f" | {pct(r['confidence']['manual_review_share'])} | {pct(r['confidence']['after_low_review_end_to_end']['rate'])} | " +
            f"{metric_with_count(r['expressions'].get('behavior', {}))} | " +
            f"{metric_with_count(r['expressions'].get('engine_behavior_end_to_end', {}))} | " +
            f"{r['resources']['mean_seconds_per_candidate']:.2f} | {r['resources']['model_vram_peak_mib']} |")
    lines += ["", "逐份结果与证据："]
    for path, r in reports:
        lines += [f"", f"- [{path.name}]({path.name})"]
        if r["status"] == "实测完成":
            i, c, e = r["identification"], r["confidence"], r["expressions"]
            lines += [f"  - 查准 {pct(i['precision'])}，查全 {pct(i['recall'])}；漏检 {i['missed']}；多报 {i['extra']}。",
                      f"  - 高置信五字段全对 {pct(c['queues']['batch']['rate'])}，低置信 {pct(c['queues']['review']['rate'])}；已检出范围修正后 {pct(c['after_low_review_on_detected']['rate'])}。",
                      f"  - 规则/模型/一致法微平均：" + " / ".join(pct(r["fields"][m]["micro"]["rate"]) for m in ("rule", "llm", "consensus")) + "。",
                      f"  - Token {r['resources']['total_tokens']}；调用 {r['resources']['calls']}；缓存命中 {r['resources']['cache_hits']}；缺失用量 {r['resources']['usage_missing_calls']}。"]
            if "first_syntax" in e:
                lines += [f"  - 表达式首次语法 {pct(e['first_syntax']['rate'])}、路径 {pct(e['first_paths']['rate'])}；修正后语法 {pct(e['final_syntax']['rate'])}、路径 {pct(e['final_paths']['rate'])}；可用建议 {pct(e['usable']['rate'])}；{e['test_job_count']} 个测试作业。"]
    (out / "e6-summary.md").write_text("\n".join(lines)+"\n", encoding="utf-8")


def scoring_source_hash() -> str:
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def rescore(path: Path) -> Path:
    """只重算已完成报告的指标；候选、调用、资源、原抽取哈希和测试作业原样保留。"""
    report = json.loads(path.read_text(encoding="utf-8"))
    if report.get("status") != "实测完成":
        raise ValueError("只能重算已完成的实测报告")
    name = next((key for key, value in DOCS.items() if value[0] == report.get("document")), None)
    if name is None:
        raise ValueError("报告的 document 没有对应评测金标")
    gold = read_yaml(SEED / f"obligations.{name}.yaml")
    ontology = read_yaml(SEED / "ontology.yaml")
    candidates = report["candidates"]
    fields, rows = field_metrics(candidates, gold["obligations"], ontology)
    report.update(identification=identification_metrics(candidates, gold["obligations"]),
                  fields=fields, field_details=rows,
                  confidence=confidence_metrics(candidates, gold["obligations"], rows),
                  expressions=(expression_metrics(candidates, gold, report["test_jobs"])
                               if report["config"]["expressions"] else {"status": "未启用"}),
                  scoring_source_sha256=scoring_source_hash(),
                  rescored=time.strftime("%Y-%m-%d %H:%M:%S%z"))
    write_json(path, report)
    return path


def probe_model(client: LLMClient, out: Path, backend: str) -> None:
    """探测用量独立落盘，包括失败请求，不并入候选抽取成本。"""
    offset = len(client.calls)
    error = None
    try:
        client.chat_json([{"role": "user", "content": '只输出 JSON：{"ready":true}'}], max_tokens=64)
    except Exception as exc:
        error = type(exc).__name__
        raise
    finally:
        path = out / f"e6-preflight-{backend}-{time.time_ns()}.json"
        write_json(path, {"status": "连通性探测", "backend": backend, "model": client.model,
                          "calls": client.calls[offset:], "error": error,
                          "finished": time.strftime("%Y-%m-%d %H:%M:%S%z")})


def reference_client() -> LLMClient:
    # 用户变量由调用本脚本的 PowerShell 注入进程；不输出值、不写入结果。
    # 参照端沿用原 OpenAI 兼容请求体，不继承本地推理服务的模板。
    if os.getenv("DEEPSEEK_API_KEY"):
        return LLMClient(backend="ollama", base_url="https://api.deepseek.com/v1", model=os.getenv("SHENRU_REFERENCE_MODEL", "deepseek-flash"),
                          api_key=os.environ["DEEPSEEK_API_KEY"], schema_mode=False, timeout=90,
                          extra_body={"thinking": {"type": "disabled"}})
    if os.getenv("GLM_API_KEY"):
        return LLMClient(backend="ollama", base_url="https://open.bigmodel.cn/api/paas/v4", model=os.getenv("SHENRU_REFERENCE_MODEL", "glm-4-plus"),
                          api_key=os.environ["GLM_API_KEY"], schema_mode=False, timeout=90)
    raise ValueError("未找到 DEEPSEEK_API_KEY 或 GLM_API_KEY")


def main() -> None:
    ap = argparse.ArgumentParser(description="E6 半自动本体构建实测")
    ap.add_argument("--documents", nargs="+", choices=list(DOCS), default=list(DOCS))
    ap.add_argument("--backend", choices=["local", "reference"], default="local")
    ap.add_argument("--no-expressions", action="store_true")
    ap.add_argument("--request-timeout", type=float, default=180, help="本地单次请求的等待秒数，含模型冷加载")
    ap.add_argument("--summary-only", action="store_true")
    ap.add_argument("--rescore", nargs="+", type=Path, help="只重算已有报告指标，不调用模型或改动候选")
    ap.add_argument("--output", type=Path, default=ROOT / "eval/results")
    args = ap.parse_args()
    if args.rescore:
        for path in args.rescore:
            rescore(path)
            print(f"指标已重算：{path}", flush=True)
        for out in {path.parent.resolve() for path in args.rescore}:
            summarize(out)
        return
    args.output.mkdir(parents=True, exist_ok=True)
    if args.summary_only:
        summarize(args.output)
        return
    try:
        client = reference_client() if args.backend == "reference" else LLMClient(timeout=args.request_timeout)
        if not client.base_url or not client.model:
            raise ValueError("未配置模型：需要 SHENRU_LLM_BASE_URL / SHENRU_LLM_MODEL")
        # 用非评测条款做连通性检测；请求用量单独留证，不计每条候选成本。
        probe_model(client, args.output, args.backend)
    except Exception as exc:
        if args.backend == "local":
            raise
        path = args.output / f"e6-reference-unavailable-{time.strftime('%Y%m%d-%H%M%S')}.json"
        write_json(path, {"status": "未测", "backend": "reference", "reason": f"{type(exc).__name__}: {exc}"})
        summarize(args.output)
        print("大模型接口不可用，已记录未测原因。", flush=True)
        return
    for name in args.documents:
        run_document(name, client, args.output, args.backend, not args.no_expressions)
        summarize(args.output)


if __name__ == "__main__":
    main()
