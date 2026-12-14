"""第三轮在线作答与复核：断点续跑，只输出汇总，不暴露内部题目或错题。"""
from __future__ import annotations

import argparse
import json
import hashlib
import os
from pathlib import Path
import time
import threading
import urllib.error
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor

from eval.pack_iter3 import OUT, ROOT, questions, service, write
from eval.e5_run import Runner, PACK_SYS, PACK_TOOL, TOOLS
from eval.e5_qa import make_dual_judges, score_dual

BASES = {"deepseek-flash": ("https://api.deepseek.com/v1", "DEEPSEEK_API_KEY"),
         "glm-5.3": ("https://open.bigmodel.cn/api/coding/paas/v4", "GLM_API_KEY")}


class RateGate:
    """最多两个在线请求；遇限流或暂时故障后降为一个，已发请求自然结束。"""
    def __init__(self, limit=2):
        self.limit, self.active = limit, 0
        self.condition = threading.Condition()

    @contextmanager
    def slot(self):
        with self.condition:
            self.condition.wait_for(lambda: self.active < self.limit)
            self.active += 1
        try:
            yield
        finally:
            with self.condition:
                self.active -= 1
                self.condition.notify_all()

    def reduce(self):
        with self.condition:
            if self.limit > 1:
                self.limit = 1
                print("接口暂时失败，后续请求降为并发1并继续退避重试。", flush=True)


def install_limits(workers):
    from eval import e5_run, e5_qa
    gates = {"glm": RateGate(workers), "deepseek": RateGate(workers)}
    def gate(url):
        return gates["deepseek" if "deepseek.com" in url else "glm"]
    original_open, original_judge = e5_run.urlopen, e5_qa._request_completion
    @contextmanager
    def limited_open(request, **kwargs):
        limiter = gate(request.full_url)
        with limiter.slot():
            try:
                with original_open(request, **kwargs) as response:
                    yield response
            except Exception:
                limiter.reduce()
                raise
    def limited_judge(base, key, body, timeout):
        limiter = gate(base)
        with limiter.slot():
            try:
                return original_judge(base, key, body, timeout)
            except Exception:
                limiter.reduce()
                raise
    e5_run.urlopen, e5_qa._request_completion = limited_open, limited_judge
    return gates


def public(obj):
    if isinstance(obj, dict):
        return {k: public(v) for k, v in obj.items() if k not in ("rows", "争议列表")}
    return obj


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", required=True)
    ap.add_argument("--splits", nargs="+", choices=["tune", "internal", "old40", "report80"], required=True)
    ap.add_argument("--models", nargs="+", choices=list(BASES), default=list(BASES))
    ap.add_argument("--config", type=Path, required=True)
    ap.add_argument("--workers", type=int, choices=[1, 2], default=2)
    ap.add_argument("--judge-rule", choices=["v1", "v2"], default="v1",
                    help="v2 用本阶段已有答卷与原评分做并列复评，另存至第四轮目录")
    a = ap.parse_args()
    if a.judge_rule == "v2":
        from eval.pack_iter4 import OUT as iter4_out, answers_at, frozen_config, open_service
        from eval.pack_iter4_judge import score_group
        if "report80" in a.splits:
            frozen_config()
        install_limits(a.workers)
        svc = open_service(False)
        for model in a.models:
            for split in a.splits:
                source = OUT / "online" / a.stage / model / split
                dest = iter4_out / "online" / ("iter3" if a.stage == "frozen" else a.stage) / model / split
                score_group(list(questions(split)), answers_at(source / "answers.jsonl"), svc.store,
                            dest, a.workers, source)
        return
    if "report80" in a.splits and not (OUT/"freeze.json").exists():
        raise SystemExit("报告评测须先冻结")
    config = json.loads(a.config.read_text(encoding="utf-8"))
    if config.get("向量模型"):
        os.environ["SHENRU_EMBED_MODEL"] = config["向量模型"]
        if config.get("模型路径"):
            os.environ["SHENRU_EMBED_MODEL_PATH"] = config["模型路径"]
        else:
            os.environ.pop("SHENRU_EMBED_MODEL_PATH", None)
    gates = install_limits(a.workers)
    svc = service()
    svc.pack_disabled_rules = set(config.get("关闭规则", []))
    if config.get("重排"):
        from shenru.rerank import Reranker
        svc.reranker = Reranker(cache_dir=str(ROOT / "models/rerank"), chars=config.get("文本长度", 240))
        svc.pack_semantic = config["配置"]
    svc._reranker_attempted = True
    for model in a.models:
        base, key_env = BASES[model]
        runner = Runner.__new__(Runner)
        runner.a = argparse.Namespace(mode="pack", base=base, model=model, max_steps=6, self_check=False)
        runner.key = os.environ[key_env]
        runner.svc, runner.store = svc, svc.store
        runner.system, runner.tools = PACK_SYS, [PACK_TOOL, TOOLS[1]]
        # 云端请求可以并发，本机检索与重排仍串行执行。
        tool_lock = threading.Lock()
        original_tool = runner.call_tool
        def serial_tool(name, args):
            with tool_lock:
                return original_tool(name, args)
        runner.call_tool = serial_tool
        for split in a.splits:
            dest = OUT / "online" / a.stage / model / split
            dest.mkdir(parents=True, exist_ok=True)
            manifest = {"配置": config, "模型": model, "源码": {
                name: hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in
                ("shenru/pack.py", "shenru/pack_semantic.py", "shenru/api.py", "shenru/embed.py", "shenru/rerank.py",
                 "shenru/pack_evidence.py", "eval/e5_run.py")}}
            manifest_path = dest/"run-config.json"
            if manifest_path.exists() and json.loads(manifest_path.read_text(encoding="utf-8")) != manifest:
                raise RuntimeError("断点的检索配置或源码已变化，请使用新阶段名称，不能混用回答")
            write(manifest_path, manifest)
            gold = list(questions(split))
            answers = {}
            answer_path = dest/"answers.jsonl"
            if answer_path.exists():
                for line in answer_path.read_text(encoding="utf-8").splitlines():
                    row = json.loads(line)
                    if row.get("answer"):
                        answers[row["id"]] = row
            print(model, split, "作答已有", len(answers), "总数", len(gold), flush=True)
            def answer_one(q):
                for attempt in range(8):
                    row = runner.answer(q)
                    if row.get("answer") and not row.get("error"):
                        break
                    print("作答接口退避重试，次数", attempt+1, flush=True)
                    time.sleep(min(60, 5*2**attempt))
                else:
                    raise RuntimeError("作答失败，保留断点，不跳题")
                return row
            with ThreadPoolExecutor(max_workers=a.workers) as pool:
                for row in pool.map(answer_one, [q for q in gold if q["id"] not in answers]):
                    answers[row["id"]] = row
                    with answer_path.open("a", encoding="utf-8") as f:
                        f.write(json.dumps(row, ensure_ascii=False)+"\n")
                    if len(answers) % 10 == 0:
                        print(model, split, "已答", len(answers), "/", len(gold), flush=True)
            write(dest/"meta.json", {"模型": model, "题数": len(gold), "配置": config, "初始并发": a.workers,
                  "当前接口并发": {name: gate.limit for name,gate in gates.items()}, "本机检索并发": 1, "温度": 0,
                  "最大工具轮数": 6, "方式": "pack", "自查": False, "接口": base})
            baseline, dual = make_dual_judges(BASES["glm-5.3"][0], os.environ["GLM_API_KEY"],
                BASES["deepseek-flash"][0], os.environ["DEEPSEEK_API_KEY"], dest/"judges")
            # 每十题打印一次数量；缓存复用后 score_dual 不再发送已完成请求。
            def judge_one(q):
                answer = answers[q["id"]]["answer"]
                if baseline.judge(q, answer) is None:
                    raise RuntimeError("原口径评审未完成，保留缓存，不缩小分母")
                dual.judge(q, answer)
            with ThreadPoolExecutor(max_workers=a.workers) as pool:
                for i, _ in enumerate(pool.map(judge_one, gold), 1):
                    if i % 10 == 0:
                        print(model, split, "已复核", i, "/", len(gold), flush=True)
            result = score_dual(gold, answers, svc.store, baseline, dual, workers=1)
            write(dest/"details.json", result)
            summary = public(result)
            write(dest/"summary.json", summary)
            print(model, split, json.dumps(summary["双评审"]["总体"], ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
