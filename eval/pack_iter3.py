"""第三轮隔离实验：内部验证与报告只输出汇总，禁用独立验证集。"""
from __future__ import annotations

import argparse
from collections import defaultdict
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import time
import subprocess
import sys

from eval.e5_pack import article, anchors_in
from shenru.api import Service
from shenru.build import build
from shenru.pack import RULES
from shenru.store import Store

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval/results/iter3"


def questions(split):
    if split not in ("tune", "internal", "old40", "report80"):
        raise ValueError("仅允许任务指定的四个子集")
    dev = split in ("tune", "internal")
    path = ROOT / "data/eval" / ("e5_qa_dev2.jsonl" if dev else "e5_qa.jsonl")
    with path.open(encoding="utf-8-sig") as src:
        for i, line in enumerate(x for x in src if x.strip()):
            # 先筛选行再解析，调参运行不会解析内部验证或报告题。
            take = (i < 60 if split == "tune" else 60 <= i < 120 if split == "internal"
                    else i % 3 == 0 if split == "old40" else i % 3 != 0)
            if take:
                yield json.loads(line)


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def service(embed=True):
    OUT.mkdir(parents=True, exist_ok=True)
    store = Store(OUT / "graph.sqlite")
    if not store.nodes("Document"):
        build(store, ROOT / "data/seed", ROOT / "data/raw")
    svc = Service(store)
    svc.today = "2026-11-17"  # 与第二轮完全相同的评测时点
    svc._reranker_attempted = True  # 实验只使用本次显式配置的模型，不继承运行环境的自动启用。
    if embed:
        from shenru.embed import VectorIndex
        svc.vectors = VectorIndex(store)
        start = time.perf_counter()
        svc.vectors._sync()
        print("向量索引准备秒数", round(time.perf_counter()-start, 3), flush=True)
    original = svc._rank
    @lru_cache(maxsize=4000)
    def rank(query, date, types):
        return original(query, date, list(types) if types else None)
    svc._rank = lambda query, date, types: list(rank(query, date, tuple(types) if types else None))
    return svc


def coverage(svc, split):
    rows = []
    for q in questions(split):
        start = time.perf_counter()
        pack = svc.regulation_lookup(q["question"], q.get("date"), q.get("industry"))
        elapsed = time.perf_counter()-start
        gold = {article(a) for a in q["anchors"]}
        required = pack.get("作答要点", {}).get("必须写", [])
        rows.append({"type": q["type"], "all": bool(pack.get("相关案例")) if q["type"] == "case" else gold <= anchors_in(pack),
                     "hit": len(gold & anchors_in(required)), "total": len(gold), "count": len(required),
                     "chars": sum(map(len, required)), "pack_chars": len(json.dumps(pack, ensure_ascii=False)), "seconds": elapsed})
    def agg(rs):
        return {"题数": len(rs), "依据全中率": sum(r["all"] for r in rs)/len(rs),
                "必须写覆盖率": sum(r["hit"] for r in rs)/max(1, sum(r["total"] for r in rs)),
                "必须写平均条数": sum(r["count"] for r in rs)/len(rs),
                "必须写平均字数": sum(r["chars"] for r in rs)/len(rs),
                "包平均字符": sum(r["pack_chars"] for r in rs)/len(rs), "包最大字符": max(r["pack_chars"] for r in rs),
                "平均秒数": sum(r["seconds"] for r in rs)/len(rs)}
    by_type = defaultdict(list)
    for row in rows:
        by_type[row["type"]].append(row)
    return {"总体": agg(rows), "分题型": {t: agg(rs) for t, rs in sorted(by_type.items())}}


class CachedReranker:
    """实验分数缓存只存哈希和数值；改变模型、文本长度后自动隔离。"""
    def __init__(self, model):
        self.model = model
        self.path = OUT / f"rerank-cache-{model.chars}.jsonl"
        self.cache = {}
        self.timings = []
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                row = json.loads(line)
                self.cache[row["key"]] = row["scores"]

    def scores(self, query, texts):
        key = hashlib.sha256(json.dumps([self.model.model_name, self.model.chars, query, texts], ensure_ascii=False).encode()).hexdigest()
        if key not in self.cache:
            start = time.perf_counter()
            values = self.model.scores(query, texts)
            elapsed = time.perf_counter()-start
            self.timings.append({"查询哈希": hashlib.sha256(query.encode()).hexdigest(), "候选数": len(texts), "秒数": elapsed})
            self.cache[key] = values
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"key": key, "scores": values, "seconds": elapsed})+"\n")
        return self.cache[key]


def vector_compare(model):
    svc = service(False)
    from shenru.embed import VectorIndex
    start = time.perf_counter()
    svc.vectors = VectorIndex(svc.store, model=model)
    load_seconds = time.perf_counter()-start
    # 为准确测索引耗时，使用独立模型键已有向量时明确报告热缓存。
    existing = svc.store.db.execute("SELECT count(*) FROM vectors WHERE model=?", [model]).fetchone()[0]
    start = time.perf_counter()
    svc.vectors._sync()
    index_seconds = time.perf_counter()-start
    result = {"模型": model, "加载秒数": load_seconds, "已有缓存向量": existing, "索引秒数": index_seconds, "子集": {}}
    for split in ("tune", "internal", "old40"):
        rows = []
        for q in questions(split):
            if q["type"] in ("case", "unanswerable"):
                continue
            start = time.perf_counter()
            ranking = svc._rank(q["question"], q.get("date") or svc.today, ["Obligation", "Clause"])
            seconds = time.perf_counter()-start
            gold = {article(a) for a in q["anchors"]}
            hits = {}
            for depth in (20, 60, 100):
                got = {article(f"{n.props['doc']}#{n.props['clause']}" if n.type == "Obligation" else n.node_id) for _, n in ranking[:depth]}
                hits[depth] = (int(gold <= got), len(gold & got), len(gold))
            rows.append((hits, seconds))
        result["子集"][split] = {"题数": len(rows), "查询平均秒数": sum(s for _, s in rows)/len(rows),
            "召回": {str(k): {"全中率": sum(r[k][0] for r, _ in rows)/len(rows),
                              "锚点覆盖率": sum(r[k][1] for r, _ in rows)/sum(r[k][2] for r, _ in rows)} for k in (20, 60, 100)}}
        print(model, split, json.dumps(result["子集"][split], ensure_ascii=False), flush=True)
    write(OUT / "vectors" / (model.split('/')[-1]+".json"), result)


def semantic_stages():
    from shenru.rerank import Reranker
    # 大向量的完整包验证在独立进程中完成并释放模型，随后才加载重排模型。
    large_path = OUT/"stages/large-policy.json"
    if not large_path.exists():
        env = dict(os.environ, SHENRU_EMBED_MODEL="Xenova/bge-large-zh-v1.5",
                   SHENRU_EMBED_MODEL_PATH=str(ROOT / "models/embed/bge-large-zh-v1.5-prepared"))
        print("开始大向量完整依据包验证；独立进程结束后再加载重排。", flush=True)
        with (ROOT/"eval/iter3-large-policy.log").open("w", encoding="utf-8") as log:
            subprocess.run([sys.executable, "-m", "eval.pack_iter3", "coverage", "--name", "large-policy",
                            "--disable", "definitions,forms"], env=env, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                           check=True, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    svc = service()
    correction = OUT / "ablation/without_aliases_complete.json"
    if not correction.exists():
        svc.pack_disabled_rules = {"aliases"}
        corrected = {"关闭规则": ["aliases"], "说明": "同时关闭查询扩展、方面别名和事故段落别名；保留早期仅关查询扩展的初测文件。", "子集": {}}
        for split in ("tune", "internal", "old40"):
            corrected["子集"][split] = coverage(svc, split)
            write(correction, corrected)
            print("完整别名消融", split, json.dumps(corrected["子集"][split]["总体"], ensure_ascii=False), flush=True)
    svc.pack_disabled_rules = {"definitions", "forms"}
    load_start = time.perf_counter()
    model = Reranker(cache_dir=str(ROOT / "models/rerank"), chars=240)
    load_seconds = time.perf_counter()-load_start
    from shenru.embed import node_text
    q = next(questions("tune"))
    nodes = [n for _, n in svc._rank(q["question"], q.get("date") or svc.today, ["Clause", "Obligation"])][:60]
    timings = []
    chosen = (60, 240)
    for depth, chars in ((60, 240), (60, 128), (40, 128), (24, 128), (16, 128), (8, 96), (4, 96)):
        model.chars = chars
        elapsed = []
        for _ in range(3):
            model.cache.clear()
            start = time.perf_counter()
            model.scores(q["question"], [node_text(n) for n in nodes[:depth]])
            elapsed.append(time.perf_counter()-start)
        timings.append({"候选数": depth, "文本字符上限": chars, "秒数": elapsed})
        print("CPU重排实测", depth, chars, elapsed, flush=True)
        chosen = (depth, chars)
        if max(elapsed[1:]) <= 2:
            break
    write(OUT / "rerank-benchmark.json", {"模型": model.model_name, "线程": 4, "加载秒数": load_seconds, "测试": timings, "采用": chosen})
    model.chars = chosen[1]
    svc.reranker = CachedReranker(model)
    svc._reranker_attempted = True
    base = {"depth": chosen[0], "threshold": .15, "diversity": False, "structure": False, "cases": False}
    # 先只用调参60题选择阈值；旧40题单独报告，不用于内部验证择优。
    sweep = {}
    for threshold in (.05, .15, .3, .5):
        svc.pack_semantic = dict(base, threshold=threshold)
        sweep[str(threshold)] = coverage(svc, "tune")
        write(OUT / "threshold-tune.json", sweep)
        print("阈值调参", threshold, json.dumps(sweep[str(threshold)]["总体"], ensure_ascii=False), flush=True)
    best = max(sweep, key=lambda t: (sweep[t]["总体"]["必须写覆盖率"], sweep[t]["总体"]["依据全中率"], -sweep[t]["总体"]["包平均字符"]))
    base["threshold"] = float(best)
    profiles = [("rerank", base), ("structure", dict(base, structure=True)),
                ("diversity", dict(base, structure=True, diversity=True)),
                ("cases", dict(base, structure=True, diversity=True, cases=True))]
    reference = json.loads((OUT/"stages/policy.json").read_text(encoding="utf-8"))["子集"]["internal"]["总体"]
    best_name, stale, decisions = "policy", 0, []
    large = json.loads(large_path.read_text(encoding="utf-8"))["子集"]["internal"]["总体"]
    metrics = ("依据全中率", "必须写覆盖率")
    improved = all(large[k] >= reference[k] for k in metrics) and any(large[k] > reference[k] for k in metrics)
    if improved:
        reference, best_name = large, "large-policy"
    else:
        stale = 1
    decisions.append({"阶段": "large-policy", "内部验证无退步且有提高": improved, "连续无提高": stale})
    for index, (name, config) in enumerate(profiles):
        svc.pack_semantic = config
        result = {"配置": config, "子集": {}}
        for split in ("tune", "internal", "old40"):
            result["子集"][split] = coverage(svc, split)
            write(OUT / "stages" / (name+".json"), result)
            print(name, split, json.dumps(result["子集"][split]["总体"], ensure_ascii=False), flush=True)
        current = result["子集"]["internal"]["总体"]
        metrics = ("依据全中率", "必须写覆盖率")
        # 一项上涨而另一项退步不作为通过；不可用更长的候选编号列表掩盖清单退步。
        improved = all(current[k] >= reference[k] for k in metrics) and any(current[k] > reference[k] for k in metrics)
        stale = 0 if improved else stale+1
        decisions.append({"阶段": name, "内部验证无退步且有提高": improved, "连续无提高": stale})
        if improved:
            reference, best_name = current, name
        if stale >= 2:
            break
    selected = json.loads((OUT/"stages"/(best_name+".json")).read_text(encoding="utf-8"))
    selected_config = {"关闭规则": ["definitions", "forms"], "重排": best_name not in ("policy", "large-policy"),
                       "向量模型": "Xenova/bge-large-zh-v1.5" if best_name == "large-policy" else "BAAI/bge-small-zh-v1.5",
                       "模型路径": str(ROOT / "models/embed/bge-large-zh-v1.5-prepared") if best_name == "large-policy" else None,
                       "文本长度": chosen[1], "配置": selected.get("配置", {})}
    write(OUT/"selected-config.json", selected_config)
    write(OUT/"stop-decision.json", {"决策": decisions, "选定": best_name, "连续无提高": stale,
          "未继续运行": [name for name, _ in profiles[index+1:]],
          "停止规则": "连续两项内部验证均没有无退步的提高即停止，不再追加或启用未验证改动。"})
    write(OUT / "rerank-timings.json", svc.reranker.timings)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["ablation", "coverage", "vectors", "semantic"])
    ap.add_argument("--model", default="BAAI/bge-small-zh-v1.5")
    ap.add_argument("--name", default="baseline")
    ap.add_argument("--disable", default="")
    ap.add_argument("--config", type=Path)
    ap.add_argument("--report", action="store_true")
    a = ap.parse_args()
    if a.mode == "vectors":
        vector_compare(a.model)
        return
    if a.mode == "semantic":
        semantic_stages()
        return
    if a.report and not (OUT / "freeze.json").exists():
        raise SystemExit("报告评测须先冻结")
    config = json.loads(a.config.read_text(encoding="utf-8")) if a.config else None
    if config and config.get("向量模型"):
        os.environ["SHENRU_EMBED_MODEL"] = config["向量模型"]
        if config.get("模型路径"):
            os.environ["SHENRU_EMBED_MODEL_PATH"] = config["模型路径"]
        else:
            os.environ.pop("SHENRU_EMBED_MODEL_PATH", None)
    svc = service()
    if config and config.get("重排"):
        from shenru.rerank import Reranker
        svc.reranker = Reranker(cache_dir=str(ROOT / "models/rerank"), chars=config.get("文本长度", 240))
        svc.pack_semantic = config["配置"]
    variants = [("baseline", set())] + [("without_"+r, {r}) for r in RULES] if a.mode == "ablation" else [(a.name, set(filter(None, a.disable.split(","))))]
    for name, disabled in variants:
        dest = OUT / ("ablation" if a.mode == "ablation" else "stages") / (name+".json")
        if dest.exists():
            raise SystemExit(f"结果已存在，不覆盖：{dest}")
        svc.pack_disabled_rules = set(config["关闭规则"]) if config else disabled
        result = {"关闭规则": sorted(svc.pack_disabled_rules), "运行配置": config, "子集": {}}
        for split in (["report80"] if a.report else ["tune", "internal", "old40"]):
            result["子集"][split] = coverage(svc, split)
            write(dest, result)
            print(name, split, json.dumps(result["子集"][split]["总体"], ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
