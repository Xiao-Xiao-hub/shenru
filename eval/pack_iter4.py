"""第四轮按第三轮的隔离子集运行，只打印整组进度与汇总。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import datetime
from http.client import IncompleteRead, RemoteDisconnected
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from urllib import request as http
from urllib.error import HTTPError
from urllib.parse import urlsplit

from eval import e5_run, e5_transport
from eval.e5_pack import anchors_in, article
from eval.pack_iter3 import ROOT, questions, write
from eval.pack_iter3_online import BASES, install_limits
from shenru.api import Service
from shenru.build import build
from shenru.store import Store

OUT = ROOT / "eval/results/iter4"
PREVIOUS = ROOT / "eval/results/iter3/online/frozen"
LOCAL = "shenru-nexent-qwen35:9b-24k"
SPLITS = ("tune", "old40", "internal", "report80")
SIZES = dict(zip(SPLITS, (60, 40, 60, 80)))
LOCAL_LOCK = ROOT / "run/gpu.lock"
RAW = ROOT / "data/raw"


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def answers_at(path):
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8-sig") as src:
        rows = [json.loads(line) for line in src if line.strip()]
    answers = {row["id"]: row for row in rows}
    if len(rows) != len(answers) or any(not row.get("answer") or row.get("error") for row in rows):
        raise ValueError("回答断点存在重复、空回答或错误")
    return answers


def open_service(embed):
    db = Store(ROOT / "data/iter4-index.db")
    if not db.nodes("Document"):
        build(db, ROOT / "data/seed", RAW)
    svc = Service(db)
    svc.today = e5_run.TODAY
    svc._reranker_attempted = True
    if embed:
        from shenru.embed import VectorIndex
        svc.vectors = VectorIndex(db)
        svc.vectors._sync()
    return svc


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True, encoding="utf-8").strip()


def frozen_config():
    path = "eval/results/iter4/freeze.json"
    config = json.loads(git("show", f"HEAD:{path}"))
    commit = git("log", "-1", "--format=%H", "--", path)
    if git("diff", commit, "--", "shenru", "eval/*.py", "data/seed", "data/eval"):
        raise RuntimeError("冻结提交后实现发生了变化")
    return config


@contextmanager
def gpu_lock():
    stamp = "pack-iter4 " + datetime.now().astimezone().isoformat()
    while True:
        try:
            with LOCAL_LOCK.open("x", encoding="utf-8") as f:
                f.write(stamp)
            break
        except FileExistsError:
            print("显卡锁已占用，60 秒后再查。", flush=True)
            time.sleep(60)
    try:
        yield
    finally:
        if LOCAL_LOCK.read_text(encoding="utf-8") == stamp:
            LOCAL_LOCK.unlink()


def answer_group(model, plan, budget, gold, dest, svc, workers):
    dest.mkdir(parents=True, exist_ok=True)
    base, key = BASES.get(model, ("http://127.0.0.1:11434/v1", None))
    config = dict(model=model, base=base, plan=plan, budget=budget, max_steps=6,
                  prompt=e5_run.PLAN_SYS if plan else None, embed=svc.vectors.model_name,
                  options=dict(e5_run.EXTRA_BODY), temperature=0, date=svc.today,
                  raw=str(RAW), self_check=False,
                  source={p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest() for p in
                          ("shenru/pack.py", "shenru/api.py", "eval/e5_run.py")})
    manifest = dest / "run-config.json"
    if manifest.exists() and read(manifest) != config:
        raise ValueError("已有断点的源码或参数不同")
    write(manifest, config)
    path = dest / "answers.jsonl"
    rows = answers_at(path)
    runner = e5_run.Runner.__new__(e5_run.Runner)
    runner.a = argparse.Namespace(mode="pack", base=base, model=model, max_steps=6,
                                  plan=plan, pack_budget=budget if budget != 8500 else None, self_check=False)
    runner.svc, runner.store = svc, svc.store
    runner.key = os.environ[key] if key else None
    runner.system, runner.tools = e5_run.PACK_SYS, [e5_run.PACK_TOOL, e5_run.TOOLS[1]]
    lock = threading.Lock()
    lookup = runner.call_tool
    def serial_tool(name, args):
        with lock:
            return lookup(name, args)
    runner.call_tool = serial_tool

    def one(q):
        for attempt in range(5):
            row = runner.answer({"id": q["id"], "question": q["question"]})
            if row.get("answer") and not row.get("error"):
                for result in row.get("tool_results", []):
                    if result["tool"] == "regulation_lookup" and "错误" in json.loads(result["result"]):
                        raise RuntimeError("依据包调用出错，停止该组，保留断点")
                return row
            error = row.get("error") or ""
            status = re.search(r"HTTP Error (\d{3})", error)
            category = ("HTTP " + status[1] if status else
                        next((name for name in ("TimeoutError", "URLError", "ConnectionResetError", "RemoteDisconnected",
                              "IncompleteRead", "JSONDecodeError", "模型未返回非空回答") if name in error), "其他接口错误"))
            print(model, "作答失败，正在退避", attempt + 1, category, flush=True)
            time.sleep(min(60, 5 * 2 ** attempt))
        raise RuntimeError("作答接口连续失败，未计分")
    print(model, dest.parent.parent.name, dest.name, "已答", len(rows), "/", len(gold), flush=True)
    # 先取得文件句柄再发送请求。Windows 上短时读取文件可能妨碍重新以追加方式打开。
    for attempt in range(8):
        try:
            checkpoint = path.open("a", encoding="utf-8")
            break
        except PermissionError:
            if attempt == 7:
                raise
            time.sleep(min(5, 0.25 * 2**attempt))
    with checkpoint, ThreadPoolExecutor(workers) as pool:
        pending = [pool.submit(one, q) for q in gold if q["id"] not in rows]
        failure = None
        for future in as_completed(pending):
            if future.cancelled():
                continue
            try:
                row = future.result()
            except Exception as exc:
                failure = exc
                for waiting in pending:
                    waiting.cancel()
                continue
            checkpoint.write(json.dumps(row, ensure_ascii=False) + "\n")
            checkpoint.flush()
            rows[row["id"]] = row
            if len(rows) % 10 == 0:
                print(model, dest.name, "已答", len(rows), "/", len(gold), flush=True)
        if failure:
            raise failure
    if rows.keys() != {q["id"] for q in gold}:
        raise ValueError("回答与题组不一致")
    return rows


def measure(gold, rows):
    # 记录模型实际收到的全部 lookup 依据包；cite 不算检索命中。
    units = []
    for q in gold:
        row = rows[q["id"]]
        packs = [json.loads(t["result"]) for t in row["tool_results"] if t["tool"] == "regulation_lookup"]
        target = {article(a) for a in q["anchors"]}
        required = [p.get("作答要点", {}).get("必须写", []) for p in packs]
        all_anchors = bool(packs) and target <= anchors_in(packs)
        usages = row.get("usage") or []
        plan = row.get("plan") or {}
        usage = plan.get("usage") or {}
        units.append(dict(kind=q["type"], n=1, all=int(bool(packs) and (
            any(p.get("相关案例") for p in packs) if q["type"] == "case" else all_anchors)),
            all_anchors=int(all_anchors),
            hit=len(target & anchors_in(required)), total=len(target),
            seconds=row["seconds"], plans=int(bool(plan)), parsed=int(bool(plan.get("queries"))),
            plan_seconds=plan.get("seconds", 0), plan_in=usage.get("prompt_tokens", 0),
            plan_out=usage.get("completion_tokens", 0), usage_missing=sum(u is None for u in usages),
            input=sum((u or {}).get("prompt_tokens", 0) for u in usages),
            output=sum((u or {}).get("completion_tokens", 0) for u in usages),
            chars=sum(len(json.dumps(p, ensure_ascii=False)) for p in packs), calls=len(packs)))
    def totals(items):
        return {k: sum(u[k] for u in items) for k in items[0] if k != "kind"}
    return {"总体": totals(units), "分题型": {kind: totals([u for u in units if u["kind"] == kind])
                                       for kind in sorted({u["kind"] for u in units})}}


def run(a):
    local = a.model == LOCAL
    old = a.stage == "iter3"
    if old and (local or a.action == "answer"):
        raise ValueError("第三轮在线答卷只读复评")
    if "report80" in a.splits or local:
        config = frozen_config()
        if not old and a.stage != "local-base":
            if config["模型"][a.model] != {"plan": a.plan, "budget": a.budget}:
                raise ValueError("报告题只能使用冻结参数")
    if local:
        e5_run.EXTRA_BODY.update(reasoning_effort="low", max_tokens=4096)
    gates = install_limits(a.workers)
    # 同一 GLM 接口承担作答和复评。后续批次沿用较低的起始并发，避免每次换档都从 12 重新冲击接口。
    glm_answers_done = (OUT / "online/plan-40000/glm-5.3/internal/metrics.json").exists()
    # 开发答卷收齐后，原来留给作答的两个网络请求槽可以交给评审。
    score_limit = 6 if glm_answers_done else 4
    gates["glm"].limit = min(a.workers, 2 if a.action == "answer" else score_limit)
    local_proxy = urlsplit(http.getproxies().get("https", "")).hostname in ("127.0.0.1", "localhost", "::1")
    for provider, gate in gates.items():
        gate.direct = threading.Event()
        gate.start_limit = gate.limit
        gate.quiet_since = time.monotonic()
        gate.successes = 0
        original_slot = gate.slot
        @contextmanager
        def recovering_slot(gate=gate, enter=original_slot, provider=provider):
            with enter():
                try:
                    yield
                except (RemoteDisconnected, IncompleteRead):
                    if local_proxy and not gate.direct.is_set():
                        gate.direct.set()
                        print(provider, "代理连接提前关闭，本批后续请求直连原接口。", flush=True)
                    raise
            with gate.condition:
                gate.successes += 1
                if (gate.limit < gate.start_limit and gate.successes >= 12
                        and time.monotonic() - gate.quiet_since >= 180):
                    gate.limit += 1
                    gate.quiet_since = time.monotonic()
                    gate.successes = 0
                    gate.condition.notify_all()
                    print("接口连续成功，恢复一个并发槽，当前", gate.limit, flush=True)
        gate.slot = recovering_slot
        def reduce(gate=gate):
            with gate.condition:
                now = time.monotonic()
                gate.quiet_since = now
                gate.successes = 0
                if gate.limit > 1 and now >= getattr(gate, "next_reduction", 0):
                    gate.limit = max(1, gate.limit // 2)
                    gate.next_reduction = now + 30
                    print("接口退避，后续并发降至", gate.limit, flush=True)
        gate.reduce = reduce
    # 旧传输层会在内部消化前三次 429。第一次响应就缩小对应接口的并发窗口。
    raw_open = e5_transport.original_urlopen
    direct = http.build_opener(http.ProxyHandler({}))
    providers = {"open.bigmodel.cn": "glm", "api.deepseek.com": "deepseek"}
    def rate_aware(request, *args, **kwargs):
        provider = providers.get(urlsplit(getattr(request, "full_url", request)).hostname)
        try:
            if provider and gates[provider].direct.is_set():
                return direct.open(request, *args, **kwargs)
            return raw_open(request, *args, **kwargs)
        except HTTPError as exc:
            if exc.code == 429 and provider:
                gates[provider].reduce()
            raise
    e5_transport.original_urlopen = rate_aware
    http.urlopen = rate_aware
    svc = open_service(a.action == "answer")
    if local and a.action == "answer" and set(a.splits) == set(SPLITS):
        # 冻结后，先按两份原题库各自的行序作答，再从固定答卷切分统计。
        root = OUT / "local" / a.stage / LOCAL.replace(":", "_")
        for bank, splits in (("e5_qa", ("old40", "report80")), ("e5_qa_dev2", ("tune", "internal"))):
            path = ROOT / f"data/eval/{bank}.jsonl"
            with path.open(encoding="utf-8-sig") as f:
                gold = [json.loads(line) for line in f if line.strip()]
            if len(gold) != 120:
                raise ValueError("本地整库评测需要每库 120 题")
            answers = answer_group(a.model, a.plan, a.budget, gold, root / bank, svc, 1)
            for split in splits:
                subset = list(questions(split))
                dest = root / split
                dest.mkdir(parents=True, exist_ok=True)
                part = [answers[q["id"]] for q in subset]
                expected = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in part)
                saved = dest / "answers.jsonl"
                if saved.exists() and saved.read_text(encoding="utf-8") != expected:
                    raise ValueError("已有本地子集答卷与整库记录不一致")
                if not saved.exists():
                    saved.write_text(expected, encoding="utf-8")
                write(dest / "metrics.json", measure(subset, answers))
        return
    for split in a.splits:
        dest = OUT / ("local" if local else "online") / a.stage / a.model.replace(":", "_") / split
        gold = list(questions(split))
        if len(gold) != SIZES[split]:
            raise ValueError("子集大小与约定不符")
        if a.action == "answer":
            rows = answer_group(a.model, a.plan, a.budget, gold, dest, svc, 1 if local else a.workers)
        else:
            source = PREVIOUS / a.model / split if old else dest
            rows = answers_at(source / "answers.jsonl")
            if rows.keys() != {q["id"] for q in gold}:
                raise ValueError("评分输入与预期子集不一致")
            if old:
                dest.mkdir(parents=True, exist_ok=True)
                original = source / "answers.jsonl"
                digest = hashlib.sha256(original.read_bytes()).hexdigest()
                saved = dest / "answers.jsonl"
                if not saved.exists():
                    shutil.copyfile(original, saved)
                if hashlib.sha256(saved.read_bytes()).hexdigest() != digest:
                    raise ValueError("归档答卷与第三轮不同")
                write(dest / "source.json", {"来源": original.relative_to(ROOT).as_posix(), "sha256": digest})
                historical_cache = source / "judges/e5-judge-cache.jsonl"
                copied_cache = dest / "e5-judge-cache.jsonl"
                if not copied_cache.exists():
                    shutil.copyfile(historical_cache, copied_cache)
                if copied_cache.read_bytes() != historical_cache.read_bytes():
                    raise ValueError("归档原口径判分缓存与第三轮不同")
            if a.action in {"primary", "score"}:
                from eval.e5_qa import Judge, score, _iter4_write
                judge = Judge(BASES["glm-5.3"][0], "glm-5.3", os.environ["GLM_API_KEY"],
                              dest / "e5-judge-cache.jsonl", attempts=8, timeout=600)
                result = score(gold, rows, svc.store, judge, a.workers)
                if any(row.get("strict") is None for row in result["rows"]):
                    raise ValueError("调参原口径评审未全部完成")
                _iter4_write(dest, "单评-原口径", result)
            if a.action in {"v2", "score"}:
                from eval.pack_iter4_judge import score_group
                score_group(gold, rows, svc.store, dest, a.workers, dual=split == "report80")
        write(dest / "metrics.json", measure(gold, rows))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["answer", "v2", "primary", "score", "metrics"],
                    help="v2 后再单独 primary；score 仅为旧脚本兼容，会依次执行两者")
    ap.add_argument("--model", choices=[*BASES, LOCAL], required=True)
    ap.add_argument("--stage", required=True)
    ap.add_argument("--splits", choices=SPLITS, nargs="+", default=list(SPLITS[:3]))
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--budget", type=int, default=8500)
    ap.add_argument("--workers", type=int, default=2)
    a = ap.parse_args()
    if a.model == LOCAL and a.action == "answer":
        with gpu_lock():
            run(a)
    else:
        run(a)


if __name__ == "__main__":
    main()
