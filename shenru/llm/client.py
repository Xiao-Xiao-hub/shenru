"""标准库实现的 OpenAI 兼容客户端；缓存和用量均显式可查。"""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from .backend import chat_options, resolve_backend


class LLMClient:
    def __init__(self, *, base_url: str | None = None, model: str | None = None,
                 api_key: str | None = None, embed_model: str | None = None,
                 cache: str | Path | None = None, timeout: float = 180,
                 schema_mode: bool = True, reasoning_effort: str | None = None,
                 extra_body: dict[str, Any] | None = None, backend: str | None = None) -> None:
        self.base_url = (base_url or os.getenv("SHENRU_LLM_BASE_URL", "")).rstrip("/")
        self.model = model or os.getenv("SHENRU_LLM_MODEL", "")
        self.api_key = api_key if api_key is not None else os.getenv("SHENRU_LLM_API_KEY", "")
        self.embed_model = embed_model or os.getenv("SHENRU_EMBED_MODEL", "")
        cache = cache if cache is not None else os.getenv("SHENRU_LLM_CACHE", "")
        self.cache = Path(cache) if cache else None
        self.timeout, self.schema_mode = timeout, schema_mode
        self.reasoning_effort = reasoning_effort or os.getenv("SHENRU_LLM_REASONING_EFFORT")
        self.backend = resolve_backend(backend)
        self.extra_body = extra_body or {}
        self.calls: list[dict[str, Any]] = []

    def _request(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.base_url or not payload.get("model"):
            raise ValueError("未配置模型：请设置 SHENRU_LLM_BASE_URL 和对应模型环境变量")
        fingerprint = json.dumps([self.base_url, endpoint, payload], ensure_ascii=False,
                                 sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(fingerprint.encode()).hexdigest()
        path = self.cache / f"{digest}.json" if self.cache else None
        start = time.perf_counter()
        hit, result, error = False, {}, None
        try:
            if path and path.exists():
                result = json.loads(path.read_text(encoding="utf-8"))
                hit = True
            else:
                headers = {"Content-Type": "application/json"}
                if self.api_key:
                    headers["Authorization"] = f"Bearer {self.api_key}"
                req = urllib.request.Request(self.base_url + endpoint,
                                             json.dumps(payload).encode(), headers)
                try:
                    with urllib.request.urlopen(req, timeout=self.timeout) as response:
                        result = json.load(response)
                except urllib.error.HTTPError as exc:
                    # 不写响应正文，避免服务端回显凭据。
                    raise RuntimeError(f"模型接口 HTTP {exc.code}（{endpoint}）") from None
                if path:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    tmp = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
                    tmp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
                    tmp.replace(path)
            return result
        except Exception as exc:
            error = type(exc).__name__
            raise
        finally:
            usage = result.get("usage") or {}
            self.calls.append({"prompt_hash": digest, "model": payload["model"],
                               "endpoint": endpoint, "seconds": time.perf_counter() - start,
                               "cache_hit": hit, "error": error,
                               "prompt_tokens": usage.get("prompt_tokens"),
                               "completion_tokens": usage.get("completion_tokens"),
                               "total_tokens": usage.get("total_tokens")})

    def chat(self, messages: list[dict[str, str]], *, json_schema: dict | None = None,
             temperature: float = 0, max_tokens: int = 512) -> str:
        payload: dict[str, Any] = {"model": self.model, "messages": messages,
                                   "temperature": temperature, "max_tokens": max_tokens,
                                   **chat_options(self.backend, self.reasoning_effort or None, self.extra_body)}
        if json_schema is not None:
            payload["response_format"] = ({"type": "json_schema", "json_schema": {
                "name": "result", "strict": True, "schema": json_schema}}
                if self.schema_mode else {"type": "json_object"})
            if not self.schema_mode:
                payload["messages"] = [*messages, {"role": "user", "content":
                    "JSON 结构约束：" + json.dumps(json_schema, ensure_ascii=False)}]
        result = self._request("/chat/completions", payload)
        content = result["choices"][0]["message"].get("content")
        if not isinstance(content, str):
            raise ValueError("模型没有返回文本内容")
        return content

    def chat_json(self, messages: list[dict[str, str]], *, json_schema: dict | None = None,
                  temperature: float = 0, max_tokens: int = 512) -> dict[str, Any]:
        turns = [*messages, {"role": "user", "content": "只输出一个 JSON 对象，不要 Markdown 或解释。"}]
        for attempt in range(2):
            content = self.chat(turns, json_schema=json_schema or {"type": "object"},
                                temperature=temperature, max_tokens=max_tokens)
            try:
                result = json.loads(content)
                if not isinstance(result, dict):
                    raise ValueError("顶层必须是 JSON 对象")
                return result
            except ValueError as exc:
                if attempt:
                    raise ValueError(f"模型 JSON 解析失败（已重试一次）：{exc}") from exc
                turns += [{"role": "assistant", "content": content},
                          {"role": "user", "content": f"JSON 解析失败：{exc}。请修正并仅返回 JSON 对象。"}]
        raise AssertionError("不可到达")

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        result = self._request("/embeddings", {"model": self.embed_model, "input": texts})
        return [row["embedding"] for row in sorted(result["data"], key=lambda x: x["index"])]

    def usage(self) -> dict[str, Any]:
        live = [c for c in self.calls if not c["cache_hit"]]
        return {"calls": len(self.calls), "cache_hits": len(self.calls) - len(live),
                "seconds": sum(c["seconds"] for c in self.calls),
                "total_tokens": sum(c["total_tokens"] or 0 for c in live),
                "cached_tokens": sum(c["total_tokens"] or 0 for c in self.calls if c["cache_hit"]),
                "usage_missing_calls": sum(c["total_tokens"] is None for c in live),
                "failed_calls": sum(c["error"] is not None for c in self.calls)}
