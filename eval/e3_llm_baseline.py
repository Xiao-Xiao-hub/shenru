"""E3 对照：不用义务图和表达式，让模型直接读作业材料、对着检查清单下结论。

给模型的东西：一次作业的材料内容（与核查引擎看到的同一份事实，写成 YAML）+ 检查清单（当天有效的全部义务：编号、等级、要求）。
要模型输出：有问题的清单项编号 + 总结论（可作业 / 需补证 / 不得作业）。
指标与 e3_check.py 相同：问题检出的查准、查全、F1（义务一级），结论准确率。
这是“把规范和材料都丢给模型”的常见做法；与本方法比较，看确定性核查带来了什么。

用法：python -m eval.e3_llm_baseline --base <接口> --model <模型> [--key-env GLM_API_KEY] --name glm53 [--n 60] [--concurrency 4]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from shenru.build import build
from shenru.store import Store, valid_on

from .e3_defects import PROBLEM, expected_decision, make_case, sample_cases
from .e5_run import chat, strip_think

ROOT = Path(__file__).resolve().parents[1]
SEV = {"blocking": "否决项", "major": "整改项", "minor": "记录项"}

SYSTEM = """你是有限空间作业安全审核员。下面给你一次作业的材料内容和一份检查清单。
逐条对照清单检查材料：材料表明没做到、材料之间互相矛盾、表上勾了“已做到”却没有相应记录、应当有却没有提供的材料，都算“有问题”。
只能依据材料里实际写的内容判断，不要假设材料没写的事情。
总结论的规则：任何一条“否决项”没做到或材料矛盾 → 不得作业；否决项只是缺材料或缺佐证 → 需补证；否则 → 可作业。
只输出一个 JSON 对象，不要解释：{"problems": ["有问题的清单项编号", …], "decision": "可作业 / 需补证 / 不得作业"}"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--key-env")
    ap.add_argument("--name", required=True)
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--concurrency", type=int, default=2)
    a = ap.parse_args()
    key = os.environ.get(a.key_env) if a.key_env else None
    store = Store()
    build(store, ROOT / "data/seed", ROOT / "tests/_no_raw")
    cases = sample_cases(a.n)
    job_date = make_case([])[0]["job"]["date"]
    obs = [o for o in store.nodes("Obligation", status="confirmed") if valid_on(o.valid_from, o.valid_to, job_date)]
    severity = {o.node_id: o.props["severity"] for o in obs}
    checklist = "\n".join(f"{o.node_id}｜{SEV[o.props['severity']]}｜{o.props['summary']}" for o in obs)
    out_path = ROOT / "eval/results" / f"e3-llm-{a.name}.jsonl"
    done = {}
    if out_path.exists():
        for ln in out_path.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                r = json.loads(ln)
                if not r.get("error"):
                    done[r["id"]] = r

    def one(c: dict) -> dict:
        facts, expect = make_case(c["defects"])
        t0 = time.time()
        try:
            text = strip_think(chat(a.base, a.model, key, [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": f"# 作业材料\n{yaml.safe_dump(facts, allow_unicode=True, sort_keys=False)}\n# 检查清单（编号｜等级｜要求）\n{checklist}"},
            ]).get("content"))
            m = re.search(r"\{.*\}", text, flags=re.S)
            v = json.loads(m.group(0)) if m else {}
            return {"id": c["id"], "defects": c["defects"], "problems": [p for p in v.get("problems", []) if isinstance(p, str)],
                    "decision": str(v.get("decision", "")).strip(), "seconds": round(time.time() - t0, 1)}
        except Exception as e:
            return {"id": c["id"], "defects": c["defects"], "problems": [], "decision": "", "error": str(e)[:200],
                    "seconds": round(time.time() - t0, 1)}

    todo = [c for c in cases if c["id"] not in done]
    print(f"{a.model}：{len(cases)} 套，待做 {len(todo)}；清单 {len(obs)} 条", flush=True)
    with ThreadPoolExecutor(max_workers=a.concurrency) as ex:
        for r in ex.map(one, todo):
            done[r["id"]] = r
            out_path.write_text("\n".join(json.dumps(done[c["id"]], ensure_ascii=False) for c in cases if c["id"] in done) + "\n", encoding="utf-8")

    tp = fp = fn = dec_ok = n = 0
    for c in cases:
        r = done.get(c["id"])
        if not r or r.get("error"):
            continue
        n += 1
        _, expect = make_case(c["defects"])
        exp_bad = {k for k, v in expect.items() if v in PROBLEM}
        got_bad = {p for p in r["problems"] if p in severity}
        tp += len(exp_bad & got_bad)
        fp += len(got_bad - exp_bad)
        fn += len(exp_bad - got_bad)
        dec_ok += r["decision"] == expected_decision(expect, severity)
    p = tp / (tp + fp) if tp + fp else 1.0
    rc = tp / (tp + fn) if tp + fn else 1.0
    res = {"model": a.model, "cases": n, "errors": sum(1 for r in done.values() if r.get("error")), "checklist": len(obs),
           "precision": round(p, 4), "recall": round(rc, 4), "f1": round(2 * p * rc / (p + rc), 4) if p + rc else 0.0,
           "decision_accuracy": round(dec_ok / n, 4) if n else 0.0,
           "seconds_per_case": round(sum(r["seconds"] for r in done.values()) / max(len(done), 1), 1)}
    (ROOT / "eval/results" / f"e3-llm-{a.name}.summary.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(res)


if __name__ == "__main__":
    main()
