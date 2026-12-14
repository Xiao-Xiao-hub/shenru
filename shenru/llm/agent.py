"""单机对话。直接使用 FastMCP 登记的函数、参数校验与重复调用提示。"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import mistune

from ..api import Service
from ..mcp.server import build_servers
from ..web.app import url
from ..web.queries import Queries
from .backend import chat_options

MODEL = "shenru-nexent-qwen35:9b-24k"
BASE = "http://127.0.0.1:11434/v1"
TOOLS = ("regulation_lookup", "cite", "kg_search", "job_check", "job_ingest_files",
         "explain", "violation_determine", "feedback_submit", "update_apply")
MAX_STEPS = 12


def system_prompt() -> str:
    """沿用三段原文，只替换 Nexent 的代码调用、收尾标签和平台技能入口。"""
    source = Path(__file__).resolve().parents[2] / "nexent/prompts/shenru-main.md"
    prompt = "## 职责" + source.read_text(encoding="utf-8").split("## 职责", 1)[1]
    prompt = re.sub(r"^对应的技能里.*$", "查看待办、预览或驳回变更可前往网页的「知识变更」。",
                    prompt, flags=re.M)
    prompt = re.sub(r"^1\. \*\*每一轮只做一件事.*$",
                    "1. 每轮只调用一个提供的函数（用原生工具调用，参数用 JSON），或直接用 Markdown 作答。"
                    "不要输出函数调用文本、代码、XML 标签。以下示例的函数写法仅说明参数。",
                    prompt, flags=re.M)
    prompt = re.sub(r"<code>\s*print\((.*?)\)\s*</code>", r"工具调用示意：\1", prompt)
    return (prompt.replace("输出 `<final_answer>…</final_answer>`", "直接用中文作答")
            .replace("在 `<final_answer>` 里", "直接")
            .replace("`<final_answer>`", "回答")
            .replace("<final_answer>", "").replace("</final_answer>", ""))


class LocalTools:
    def __init__(self, service: Service):
        self.service = service
        self.servers = build_servers(service)
        self.routes = {}
        self.schemas = {}

    async def definitions(self):
        if not self.schemas:
            for server in self.servers.values():
                for tool in await server.list_tools():
                    if tool.name in TOOLS:
                        self.routes[tool.name] = server
                        self.schemas[tool.name] = {"type": "function", "function": {
                            "name": tool.name, "description": tool.description, "parameters": tool.inputSchema}}
        return [self.schemas[name] for name in TOOLS]

    async def call(self, name: str, args: dict) -> dict:
        await self.definitions()
        if name not in self.routes:
            return {"错误": "只能调用已绑定的工具。"}
        output = await self.routes[name].call_tool(name, args)
        # MCP 1.x 的有结构返回同时提供内容块与结构化值。
        blocks = output[0] if isinstance(output, tuple) else output
        return json.loads(blocks[0].text)

    def evidence(self, result: dict, links: dict[str, str]) -> None:
        """只给工具实际返回、当前库中存在的记录生成链接。"""
        store = self.service.store
        job, change = result.get("作业"), result.get("变更集")
        if isinstance(job, str) and store.get_job(job):
            links[url("job", job)] = "核查报告 · " + job
        if isinstance(change, str) and store.get_change_set(change):
            links[url("change", change)] = "变更预览 · " + change
        for anchor in dict.fromkeys(re.findall(r'【([^】]+)】|"锚点": "([^"]+)"',
                                               json.dumps(result, ensure_ascii=False))):
            key = anchor[0] or anchor[1]
            node = store.get_node(key)
            if node:
                links[url("node", key)] = Queries(self.service).short_title(node)
            elif row := store.get_anchor(key):
                links[url("asset", row["asset_id"]) + "#" + quote(key, safe="")] = key
        for row in result.get("结果", []):
            if isinstance(row, dict) and (key := row.get("编号")) and store.get_node(key):
                links[url("node", key)] = row.get("名称") or key


class OfflineHTML(mistune.HTMLRenderer):
    # 模型只排版文字。页面链接由工具结果生成，不取模型提供的网址或图片。
    def link(self, text, url, title=None):
        return text

    image = link


markdown = mistune.create_markdown(renderer=OfflineHTML(escape=True), plugins=["table"])


async def completion(client, base, payload, calls):
    """合并同一索引的参数片段。只转发回答正文，不转发模型的内部思考。"""
    async with client.stream("POST", base.rstrip("/") + "/chat/completions", json=payload) as response:
        response.raise_for_status()
        async for line in response.aiter_lines():
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                return
            packet = json.loads(data)
            if "error" in packet:
                raise ValueError("模型调用失败")
            if not packet.get("choices"):
                continue
            choice = packet["choices"][0]
            if choice.get("finish_reason") == "length":
                raise ValueError("输出超限")
            delta = choice.get("delta") or {}
            for part in delta.get("tool_calls") or []:
                idx = part.get("index", 0)
                call = calls.setdefault(idx, {"id": f"call_{idx}", "type": "function",
                                               "function": {"name": "", "arguments": ""}})
                if part.get("id"):
                    call["id"] = part["id"]
                fn = part.get("function", {})
                for field in ("name", "arguments"):
                    call["function"][field] += fn.get(field) or ""
            if content := delta.get("content"):
                yield content
        raise ValueError("模型响应中断")


async def chat(tools: LocalTools, question: str, history: list, *, base=BASE, model=MODEL, transport=None):
    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt()}]
    messages.extend({"role": h["role"], "content": h["content"]} for h in history[-12:]
                    if isinstance(h, dict) and h.get("role") in ("user", "assistant")
                    and isinstance(h.get("content"), str))
    messages.append({"role": "user", "content": question})
    links = {}
    payload = dict(model=model, messages=messages, temperature=0, stream=True, max_tokens=4096,
                   tools=await tools.definitions(), **chat_options("ollama", "low"))
    async with httpx.AsyncClient(transport=transport, timeout=600, trust_env=False) as client:
        for _ in range(MAX_STEPS):
            calls, text = {}, ""
            async for piece in completion(client, base, payload, calls):
                text += piece
                yield {"type": "delta", "text": piece}
            if not calls:
                if not text.strip():
                    raise ValueError("回答为空")
                yield {"type": "done", "text": text, "html": markdown(text),
                       "links": [{"label": v, "url": k} for k, v in links.items()]}
                return
            if len(calls) != 1:
                # 不批量执行写入。让模型用已有查询结果重新选一个操作，仍计入步数。
                messages.append({"role": "user", "content": "刚才一轮请求了多个工具，均未执行。请只调用一个工具，"
                                 "按我原话中的对象和单位选唯一匹配项，不换算到其他单位重复提交。"})
                continue
            call = next(iter(calls.values()))
            fn = call["function"]
            name, args = fn["name"], json.loads(fn["arguments"] or "{}")
            if not isinstance(args, dict):
                raise ValueError("工具参数必须为对象")
            messages.append({"role": "assistant", "content": text, "tool_calls": [call]})
            if name == "update_apply" and not re.fullmatch(r"确认生效[。！!]?", question):
                result = {"错误": "未确认，变更没有生效。请在知识变更页核对后确认。"}
            else:
                result = await tools.call(name, args)
            tools.evidence(result, links)
            yield {"type": "tool", "name": name, "args": args, "result": result}
            messages.append({"role": "tool", "tool_call_id": call["id"], "name": name,
                             "content": json.dumps(result, ensure_ascii=False)})
    yield {"type": "error", "text": "已到 12 步上限，未生成完整回答。请缩小问题范围后重试。"}
