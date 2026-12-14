"""串行调用慎入：python ops/nexent/ask.py "问题"；可加 --json 供评测程序读取。"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from run_checks import run_one, project_final_answer
from setup import DEFAULT_ENV, ROOT, Nexent


def summarize(record: dict) -> dict:
    """只提取真实事件；不从模型生成的代码推测工具已执行。"""
    calls = []
    seen = set()
    for event in record.get("events", []):
        if event.get("tool_name"):
            key = event.get("tool_call_id") or (event["tool_name"], json.dumps(event.get("tool_arguments"), sort_keys=True))
            if key not in seen:
                seen.add(key)
                calls.append({"name": event["tool_name"], "arguments": event.get("tool_arguments"),
                              "tool_call_id": event.get("tool_call_id")})
    errors = [e for e in record.get("events", [])
              if e.get("type") in ("error", "run_error", "max_steps_reached")]
    # 平台可能把协议失败也持久化为 completed；不能仅凭 HTTP/持久化状态报成功。
    protocol_failed = any("模型连续未遵循 Agent 输出协议" in str(e.get("content", ""))
                          for e in record.get("events", []) if e.get("type") == "final_answer")
    answer = (record.get("final_answer") or project_final_answer(record.get("events", []))).strip()
    conversations = record.get("conversation_readback", {}).get("data", [])
    messages = conversations[0].get("message", []) if conversations else []
    assistant = next((m for m in reversed(messages) if m.get("role") == "assistant"), {})
    status = assistant.get("status")
    success = (bool(answer) and record.get("http_status") == 200 and status == "completed"
               and not errors and not protocol_failed and not record.get("error"))
    return {"success": success, "answer": answer, "tools": calls,
            "persisted_status": status,
            "conversation_id": record.get("request", {}).get("conversation_id"),
            "seconds": record.get("seconds"), "errors": errors,
            "protocol_failed": protocol_failed,
            "transport_error": record.get("error") or record.get("http_error")}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question")
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV)
    parser.add_argument("--agent-id", type=int)
    parser.add_argument("--output", type=Path, help="完整 JSON 记录；同名 .sse 保存原始响应，拒绝覆盖")
    parser.add_argument("--json", action="store_true", help="输出便于批处理的 JSON")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    client = Nexent(args.env_file)
    try:
        client.login()
        agent_id = args.agent_id or next(a["agent_id"] for a in client.request("GET", "/agent/list") if a["name"] == "shenru")
        output = args.output or Path(client.env.get("SHENRU_ASK_RECORDS", str(ROOT / "run/nexent-asks"))) / f"{datetime.now():%Y%m%d-%H%M%S-%f}.json"
        result = summarize(run_one(client, agent_id, 0, output, query=args.question, verbose=False))
        result["record_path"] = str(output.resolve())
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            print(result["answer"] or "本次没有取得最终回答。")
            print("\n本次调用工具：" + (" → ".join(c["name"] for c in result["tools"]) or "无"))
            print(f"完整记录：{output.resolve()}")
        return 0 if result["success"] else 1
    except Exception as exc:
        # 不输出请求头或带凭据的完整响应。
        print(f"提问失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        client.client.close()


if __name__ == "__main__":
    raise SystemExit(main())
