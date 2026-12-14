"""在部署格式的最终助手轮加入依据核对笔记。规划轮只输出检索点。"""

import copy
import json
from functools import lru_cache

from .common import PILOT
from .convert import canonical


@lru_cache(maxsize=1)
def system():
    return json.loads((PILOT / "nexent_prompt.json").read_text())["system"]


def bundles(row, attempt, form):
    result = canonical(row | {"answer": attempt["answer"]}, form, system())
    if "tools" in result[-1]:
        tools = copy.deepcopy(result[-1]["tools"])
        for tool in tools:
            fn = tool["function"]
            params = fn["parameters"]
            fn["parameters"] = {
                k: params[k] for k in ("type", "required", "properties") if k in params
            }
            assert set(fn["parameters"]) == set(params)
        result[-1]["tools"] = tools
    final = result[-1]["messages"][-1]
    final["content"] = (
        "<think>\n" + attempt["note"] + "\n</think>\n\n" + final["content"]
    )
    return result


def api_messages(row):
    messages = []
    for m in row["messages"]:
        v = {"role": m["role"], "content": m["content"]}
        if v["role"] == "tool_response":
            v["role"] = "tool"
        elif v["role"] == "tool_call":
            v = {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": json.loads(v["content"])}],
            }
        elif v["role"] == "assistant" and v["content"].startswith("<think>"):
            note, close, answer = v["content"].partition("</think>")
            if not close:
                raise ValueError("思考段未闭合")
            v["thinking"] = note.removeprefix("<think>").strip()
            v["content"] = answer.strip()
        messages.append(v)
    return messages
