"""把思考设置转换成各后端的对话请求字段。"""
import os
from typing import Any

# Ollama 直接接收强度，其余接口使用聊天模板中的布尔开关。
THINKING_KEYS = {"ollama": None, "vllm": "enable_thinking", "mindie": "enable_thinking", "maas": "thinking"}


def resolve_backend(value: str | None = None) -> str:
    backend = os.getenv("SHENRU_LLM_BACKEND", "ollama") if value is None else value
    if backend not in THINKING_KEYS:
        raise ValueError(f"未知的 SHENRU_LLM_BACKEND {backend!r}，可选值为 {', '.join(THINKING_KEYS)}")
    return backend


def chat_options(backend: str, effort: str | None, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """保留其他附加参数。vLLM 缺省关闭思考，与 910B 实测一致。"""
    body = dict(extra or {})
    key = THINKING_KEYS[backend]
    if key is None:
        if effort is not None:
            body["reasoning_effort"] = effort
        return body

    legacy_effort = body.pop("reasoning_effort", None)
    effort = effort or legacy_effort
    template = dict(body.get("chat_template_kwargs") or {})
    if not effort and backend == "vllm" and key not in template:
        effort = "none"
    if effort:
        if effort not in ("none", "low", "medium", "high"):
            raise ValueError(f"{backend} 的思考设置须为 none、low、medium 或 high，收到 {effort!r}")
        body["chat_template_kwargs"] = {**template, key: effort != "none"}
    return body
