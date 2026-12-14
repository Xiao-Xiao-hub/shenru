"""串行运行真实 Nexent 会话；原始 SSE、逐事件与会话回读均保留。"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from setup import DEFAULT_ENV, ROOT, Nexent, write_json, environment_record

QUESTIONS = [
    "监护人能不能下去帮一把？",
    "进入前硫化氢浓度多少以内才算合格？依据是哪一条？",
    "帮我核查作业 DEMO-SEWAGE-GAS，能不能下去？",
    "作业 DEMO-SEWAGE-PAPER 还缺什么材料？",
    "2022 年 5 月检查时发现一家食品厂污水池口没挂有限空间警示标志，当时违反的是哪条规定？怎么罚？",
    "同样的情况如果发生在 2025 年 5 月呢？",
    "我觉得硫化氢的限值应该按 5 ppm 算，帮我提个修改，先别生效，告诉我会影响哪些作业的结论。",
    "化工企业的反应釜检修动火作业票有效期是多久？",
    "材料放在‘污水池清淤-0603’文件夹了，帮我看看这次清淤能不能下。",
]


def parse_sse(text: str) -> list[dict[str, Any]]:
    """按 SSE 消息边界解析，原文另存，不丢弃无法解析的数据。"""
    events = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        lines = [line[5:].lstrip(" ") for line in block.splitlines() if line.startswith("data:")]
        if not lines:
            continue
        payload = "\n".join(lines)
        try:
            value = json.loads(payload)
        except ValueError:
            value = {"unparsed_data": payload}
        events.append(value)
    return events


def project_final_answer(events: list[dict[str, Any]]) -> str:
    """按平台 finalAnswerProjection 协议还原回答，含重分类及失败尝试回滚。"""
    answer = ""
    answer_step = None
    bodies: dict[str, str] = {}
    attempts = {}
    for event in events:
        if event.get("invocation_id"):
            continue
        kind, step = event.get("type"), event.get("step_id", "")
        content = event.get("content", "")
        if not isinstance(content, str):
            continue
        if kind == "model_attempt_control":
            attempt = event.get("attempt_id")
            if event.get("phase") == "begin":
                attempts[attempt] = (answer, answer_step, copy.copy(bodies))
            elif event.get("phase") == "rollback" and attempt in attempts:
                answer, answer_step, bodies = attempts.pop(attempt)
            else:
                attempts.pop(attempt, None)
        elif kind == "model_output_thinking":
            bodies[step] = bodies.get(step, "") + content
        elif kind == "final_answer":
            if event.get("reclassify_step") and step:
                content = content or bodies.pop(step, "")
            if event.get("answer_phase") == "delta":
                if step and step != answer_step:
                    answer = ""
                answer_step = step
                answer += content
            elif content:
                answer = content
    return answer


# 追问题：题号 → 它接着哪一题问（在同一个会话里，带上那一题的问答作为历史）
FOLLOW_UPS = {6: 5}


def run_one(client: Nexent, agent_id: int, number: int, output: Path,
            query: str | None = None, verbose: bool = True, previous: dict[str, Any] | None = None) -> dict[str, Any]:
    """每题新会话（previous 给定时接着那一题的会话追问）；任何失败也保存原始证据，绝不补造工具轨迹。"""
    if output.exists() or output.with_suffix(".sse").exists():
        raise FileExistsError(f"保留已有记录，拒绝覆盖：{output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    query = query if query is not None else QUESTIONS[number - 1]
    runtime = client.env["SHENRU_NEXENT_RUNTIME_URL"].rstrip("/")
    history: list[dict[str, str]] = []
    if previous and previous.get("final_answer"):
        conversation = previous["request"]["conversation_id"]
        history = [*previous["request"].get("history", []), {"role": "user", "content": previous["question"]},
                   {"role": "assistant", "content": previous["final_answer"]}]
    else:
        response = client.client.put(runtime + "/conversation/create", json={"title": f"慎入验收 {output.parent.name} 第{number}题"})
        response.raise_for_status()
        conversation = response.json()["data"]["conversation_id"]
    agent = next(x for x in client.request("GET", "/agent/list") if x["agent_id"] == agent_id)
    version = agent.get("current_version_no") or 0
    request = {"query": query, "agent_id": agent_id, "conversation_id": conversation,
               "version_no": version, "is_debug": False, "enable_plan": False, "enable_automation_tool": False,
               "history": history, "minio_files": []}
    record: dict[str, Any] = {"number": number, "question": query, "request": request,
                             "started_at": datetime.now().astimezone().isoformat(),
                             "environment": environment_record(client.env)}
    configured = client.request("POST", "/agent/search_info", json={"agent_id": agent_id, "version_no": version})
    record["agent_configuration"] = {k: configured.get(k) for k in
        ("agent_id", "model_ids", "max_steps", "requested_output_tokens", "context_policy", "model_params_override")}
    record["agent_configuration"]["prompt_sha256"] = hashlib.sha256(configured["prompt"].encode("utf-8")).hexdigest()
    record["memory_configuration"] = client.request("GET", "/memory/config/load")
    started = time.monotonic()
    if verbose:
        print(f"开始第 {number} 题，会话 {conversation}。", flush=True)
    try:
        with output.with_suffix(".sse").open("wb") as stream:
            with client.client.stream("POST", runtime + "/agent/run", json=request) as response:
                record["http_status"] = response.status_code
                if response.is_error:
                    body = response.read()
                    stream.write(body)
                    record["http_error"] = body.decode("utf-8", errors="replace")
                else:
                    for chunk in response.iter_bytes():
                        stream.write(chunk)
                        stream.flush()
    except Exception as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"
    record["seconds"] = round(time.monotonic() - started, 3)
    record["environment_after"] = environment_record(client.env)
    raw = output.with_suffix(".sse").read_bytes()
    record["sse_sha256"] = hashlib.sha256(raw).hexdigest()
    record["events"] = parse_sse(raw.decode("utf-8", errors="replace"))
    record["final_answer"] = project_final_answer(record["events"])
    try:
        response = client.client.get(runtime + f"/conversation/{conversation}")
        response.raise_for_status()
        record["conversation_readback"] = response.json()
    except Exception as exc:
        record["readback_error"] = f"{type(exc).__name__}: {exc}"
    write_json(output, record)
    if verbose:
        print(f"第 {number} 题已留存，耗时 {record['seconds']} 秒，事件 {len(record['events'])} 条。", flush=True)
    return record


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV)
    parser.add_argument("--round", required=True)
    parser.add_argument("--cases", default="1,2,3,4,5,6,7,8,9")
    parser.add_argument("--agent-id", type=int)
    args = parser.parse_args()
    client = Nexent(args.env_file)
    client.login()
    agent_id = args.agent_id or next(x["agent_id"] for x in client.request("GET", "/agent/list") if x["name"] == "shenru")
    records: dict[int, dict[str, Any]] = {}
    for number in [int(x) for x in args.cases.split(",")]:
        path = ROOT / "nexent/transcripts" / args.round / f"{number:02d}.json"
        before = FOLLOW_UPS.get(number)
        if before and before not in records:        # 追问所接的那一题不在本次运行里：读同一轮已保存的记录
            earlier = path.with_name(f"{before:02d}.json")
            if earlier.exists():
                records[before] = json.loads(earlier.read_text(encoding="utf-8"))
        records[number] = run_one(client, agent_id, number, path, previous=records.get(before) if before else None)
    client.client.close()


if __name__ == "__main__":
    main()
