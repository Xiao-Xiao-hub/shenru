"""通用能力检查的可续跑本地作答入口。

正式作答例（题目与清单已先提交后才可执行）：
  python -m ops.finetune.general_answers --model shenru-nexent-qwen35:9b-24k
  python -m ops.finetune.general_answers --model shenru-base-b2c:9b-24k
  python -m ops.finetune.general_answers --model shenru-ft-v1-fixed:9b-24k

每条完成记录立即 fsync；中断后不会重答。它只使用题目本身的 tools，不带
本作品系统提示或工具。调用前要求已有 C-Eval 清单，且清单绝不包含题干。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import Any
from urllib import request

from ops.finetune.general_eval import DEFAULT_CACHE, DEFAULT_MANIFEST, read_manifest, sample
from shenru.llm.backend import chat_options

REPO = Path(__file__).resolve().parents[2]


def atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


try:  # 作者机器上与其他显卡任务排队；没有排队脚本时直接占用本机模型服务
    from ops.finetune.night_answers import GpuLease, PAUSE, game_running, memory_ok
except ImportError:
    PAUSE = REPO / "run" / "gpu.pause"

    class GpuLease:  # type: ignore[no-redef]
        def __init__(self, model: str, base: str) -> None:
            self.model, self.base = model, base

        def acquire(self) -> None:
            return None

        def release(self, *, unload: bool) -> None:
            return None

    def game_running() -> bool:
        return False

    def memory_ok() -> bool:
        return True
AUTHORED = REPO / "data" / "eval" / "general" / "authored.json"
RESULTS = REPO / "eval" / "results" / "general"


def read_authored(path: Path = AUTHORED) -> list[dict[str, Any]]:
    rows = json.loads(path.read_text("utf-8"))
    if not isinstance(rows, list) or len(rows) != 20 or {row["id"] for row in rows} != {f"G{i:03}" for i in range(1, 21)}:
        raise ValueError("自编题必须恰好为 G001-G020 共 20 道")
    return rows


def ceval_questions(cache: Path, manifest: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按已提交清单回读题目。题干只留在 D 盘临时缓存及请求中。"""
    import csv
    by_subject: dict[str, list[dict[str, str]]] = {}
    for source in cache.rglob("*_val.csv"):
        subject = source.name.removesuffix("_val.csv")
        with source.open("r", encoding="utf-8-sig", newline="") as handle:
            by_subject[subject] = list(csv.DictReader(handle))
    questions: list[dict[str, Any]] = []
    for item in manifest:
        source = by_subject.get(item["subject"])
        if source is None or item["row"] >= len(source):
            raise RuntimeError(f"临时 C-Eval 缓存与抽样清单不匹配：{item['subject']}:{item['row']}")
        row = source[item["row"]]
        if row.get("answer", "").strip().upper() != item["answer"]:
            raise RuntimeError(f"C-Eval 答案与已提交清单不一致：{item['subject']}:{item['row']}")
        text = "\n".join([row["question"], *(f"{key}. {row[key]}" for key in "ABCD"), "只输出一个选项字母。"])
        questions.append({"id": f"C:{item['subject']}:{item['row']}", "question": text, "answer": item["answer"]})
    if len(questions) != 104 or len({row["id"] for row in questions}) != 104:
        raise RuntimeError("C-Eval 实际题目应恰好为 104 道")
    return questions


def append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def prior_ids(path: Path) -> set[str]:
    if not path.exists():
        return set()
    rows = [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]
    ids = [row.get("id") for row in rows]
    if len(ids) != len(set(ids)) or any(not isinstance(value, str) for value in ids):
        raise RuntimeError(f"{path} 有重复或无效 id；不会覆盖或重答")
    return set(ids)


def one_call(base: str, model: str, question: dict[str, Any]) -> dict[str, Any]:
    body: dict[str, Any] = {"model": model, "messages": [{"role": "user", "content": question["question"]}],
                            "temperature": 0, "stream": False, **chat_options("ollama", "none")}
    if question.get("tools"):
        body["tools"] = question["tools"]
        body["tool_choice"] = "auto"
    started = time.monotonic()
    req = request.Request(base.rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                          headers={"Content-Type": "application/json"}, method="POST")
    with request.urlopen(req, timeout=600) as response:  # noqa: S310 -- 用户显式指定本地 Ollama 地址
        payload = json.loads(response.read())
    message = payload["choices"][0]["message"]
    if message.get("reasoning_content") or message.get("reasoning"):
        raise RuntimeError("Ollama 返回了思考正文，请核对别名与推理协议")
    calls = []
    for call in message.get("tool_calls") or []:
        function = call.get("function", {})
        try:
            args = json.loads(function.get("arguments", "{}"))
        except json.JSONDecodeError:
            args = {"_invalid": function.get("arguments", "")}
        calls.append({"name": function.get("name"), "arguments": args})
    return {"id": question["id"], "answer": message.get("content") or "", "tool_calls": calls,
            "seconds": round(time.monotonic() - started, 3)}


def run(model: str, base: str, cache: Path, manifest_path: Path, out: Path) -> None:
    manifest = read_manifest(manifest_path)
    if sample(cache) != manifest:
        raise ValueError("C-Eval 本机源文件或抽样清单与已提交版本不一致")
    host = base.rstrip("/").removesuffix("/v1")
    req = request.Request(host + "/api/show", data=json.dumps({"model": model}).encode(),
                          headers={"Content-Type": "application/json"})
    with request.urlopen(req, timeout=30) as reply:
        shown = json.load(reply)
    if not re.search(r"(?m)^num_ctx\s+24576\s*$", shown["parameters"]):
        raise ValueError(f"{model} 的上下文不是 24576")
    meta = {"model": model, "base": base, "num_ctx": 24576, "temperature": 0, "reasoning_effort": "none",
            "weights": re.findall(r"(?m)^FROM (.+)$", shown["modelfile"]),
            "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
            "authored_sha256": hashlib.sha256(AUTHORED.read_bytes()).hexdigest()}
    meta_path = out.with_suffix(".meta.json")
    if meta_path.exists():
        if json.loads(meta_path.read_text("utf8")) != meta:
            raise RuntimeError("已有答卷的模型、设置或题单指纹不同")
    elif out.exists():
        raise RuntimeError("已有答卷缺少运行元数据")
    else:
        atomic_json(meta_path, meta)
    questions = [*read_authored(), *ceval_questions(cache, manifest)]
    expected = {row["id"] for row in questions}
    done = prior_ids(out)
    if not done.issubset(expected):
        raise RuntimeError("已有回答不属于当前冻结题单；不会混用")
    todo = [row for row in questions if row["id"] not in done]
    if not todo:
        print(f"{out} 已有完整 124 题记录，不重答")
        return
    lease = GpuLease(model, base)
    try:
        while todo:
            lease.acquire()
            started = time.monotonic()
            unload = False
            try:
                while todo:
                    if PAUSE.exists() or game_running():
                        unload = True
                        break
                    item = todo[0]
                    row = one_call(base, model, item)
                    append_jsonl(out, row)
                    todo.pop(0)
                    print(item["id"], row["seconds"], flush=True)
                    if not memory_ok() or PAUSE.exists() or game_running() or time.monotonic() - started >= 22 * 60:
                        unload = True
                        break
            finally:
                lease.release(unload=True)
            if todo:
                time.sleep(60 if unload else 180)
    finally:
        lease.release(unload=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, help="Ollama 模型别名")
    parser.add_argument("--base", default="http://127.0.0.1:11434/v1", help="本地 OpenAI 兼容地址")
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--out", type=Path, help="默认 eval/results/general/<别名>/answers.jsonl")
    options = parser.parse_args()
    safe_name = options.model.replace(":", "_").replace("/", "_").replace("\\", "_")
    out = options.out or RESULTS / safe_name / "answers.jsonl"
    run(options.model, options.base, options.cache, options.manifest, out)


if __name__ == "__main__":
    main()
