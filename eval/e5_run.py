"""E5 作答器：让一个模型（任意 OpenAI 兼容接口）按三种方式回答问答题，输出给 e5_qa.py 打分的回答文件。

方式（--mode）：
  closed  闭卷：只给问题，不给任何资料。
  rag     普通检索：把图谱里所有文件、所有版本的条款原文和案例摘要当成一个普通知识库，按文字相似度取前 8 段给模型。
          不筛日期、不分新旧版本、不用义务和罚则关系——相当于“把文档丢进知识库”的常见做法。
  tools   细粒度工具：模型通过函数调用使用 kg_search / cite / kg_node / violation_determine，自己决定查几步。
  pack    依据包：模型通过函数调用使用 regulation_lookup（一次取齐依据），必要时再 cite。
          tools 和 pack 用来把“模型 + 工具”的效果和 Nexent 平台运行时的影响分开看，也用来比较两种工具粒度。
经 Nexent 智能体作答的回答文件由 ops/nexent 下的脚本生成，格式相同。

用法：
  python -m eval.e5_run --mode tools --base http://127.0.0.1:11434/v1 --model qwen3.5:9b --name local-tools
  python -m eval.e5_run --mode rag --base https://open.bigmodel.cn/api/paas/v4 --model glm-5.3 --key-env GLM_API_KEY --name glm-rag
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
import urllib.request
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from shenru.api import Service
from shenru.build import build
from shenru.llm.backend import chat_options, resolve_backend
from shenru.reason.violation import BM25, grams
from shenru.store import Store
from eval.e5_web import WEB_TOOLS, WebTools
from eval.e5_transport import urlopen

ROOT = Path(__file__).resolve().parents[1]
TODAY = "2026-11-17"
EXTRA_BODY: dict[str, Any] = {}      # 供旧评测脚本注入附加参数；命令行选项只在本次运行生效

CLOSED_SYS = f"你是有限空间作业安全方面的助手。今天是 {TODAY}。用简体中文回答，先给结论再给依据；引用规定时写出文件名和条款号。不确定或没有依据的内容要明确说不知道，不要编造条款。"
RAG_SYS = CLOSED_SYS + "\n下面给你若干段检索到的资料。只依据这些资料回答；资料里没有的，明确说“现有资料里没有找到”。引用时写出资料标注的文件名和条款号。"

FC_SYS = f"""今天是 {TODAY}。你是“慎入”，有限空间作业合规助手。你背后有一张知识图谱（法规、标准、义务、数值界限、处罚和事故案例，带原文出处和有效期），通过工具查证后回答，不凭记忆。
1. 事实只来自工具结果：条款号、原文、数值、金额、案例都照结果写；查不到就说“知识库里没有找到相关规定”，不编条款号。
2. 问过去某天的事，检索时带上那个日期，只用当时有效的规定；不引用已失效的条款回答现在的问题。
3. 注意适用范围：13 号令只适用于工贸企业；GB 46768 不适用于危险化学品生产经营、化工及医药企业和船舶。超出范围要说明。
4. 事故教训不等于法规要求；标注“待确认”的内容要明说。
5. 用简体中文，先给结论，再逐条写依据：《文件名》第×条 + 原文关键句。一般不超过 500 字。"""

PACK_TOOL = {"name": "regulation_lookup", "description": "法规问答首选：把用户的问题原话交给它，一次返回作答所需的全部依据——当天有效的规定原文（出处、有效期、等级）、违反后的罚则条文、数值界限、同一管理环节的其他要求、相关案例、文件的施行与适用范围。date（YYYY-MM-DD）是问题所指的日期，不填时自动从问题里识别，都没有就按今天。拿到结果后逐条写全“必须写”，罚则各档不得遗漏；“可以补充”按需选用，清单之外不要写。",
             "parameters": {"type": "object", "properties": {"question": {"type": "string"}, "date": {"type": "string"}, "industry": {"type": "string"}}, "required": ["question"]}}

TOOLS = [
    {"name": "kg_search", "description": "在知识图谱里检索义务、条款、阈值、案例。date（YYYY-MM-DD）给定时只返回当天有效的规定；types 可填 Obligation,Clause,Threshold,Incident,PenaltyCase（逗号分隔）。问题里点了文件名或简称时还会返回“涉及的文件”（各版本施行、失效日期和适用范围）。",
     "parameters": {"type": "object", "properties": {"query": {"type": "string"}, "date": {"type": "string"}, "types": {"type": "string"}}, "required": ["query"]}},
    {"name": "cite", "description": "取原文。输入锚点编号（如 GB46768-2025#5.9.1、MEM13-2023#A7），返回原文、所属文件、文号、生效与失效日期。",
     "parameters": {"type": "object", "properties": {"anchor_id": {"type": "string"}}, "required": ["anchor_id"]}},
    {"name": "kg_node", "description": "查看一个图谱节点的全部信息：属性、出处原文、有效期、相邻节点（如义务的罚则）。",
     "parameters": {"type": "object", "properties": {"node_id": {"type": "string"}}, "required": ["node_id"]}},
    {"name": "violation_determine", "description": "给一段事实和行为日期，认定违反了当时有效的哪些条款，并给出罚则和相似处罚案例。",
     "parameters": {"type": "object", "properties": {"facts": {"type": "string"}, "date": {"type": "string"}, "industry": {"type": "string"}}, "required": ["facts"]}},
]


def chat(base: str, model: str, key: str | None, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
         timeout: int = 600, *, extra_body: dict[str, Any] | None = None) -> dict[str, Any]:
    if extra_body is None:
        extra_body = chat_options(resolve_backend(), None, EXTRA_BODY)
    body: dict[str, Any] = {"model": model, "messages": messages, "temperature": 0, **extra_body}
    if tools:
        body["tools"] = [{"type": "function", "function": t} for t in tools]
    last = ""
    for attempt in range(4):
        try:
            req = urllib.request.Request(f"{base.rstrip('/')}/chat/completions", data=json.dumps(body).encode(), headers={
                "Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})})
            with urlopen(req, timeout=timeout) as resp:
                response = json.loads(resp.read())
                message = response["choices"][0]["message"]
                message["_usage"] = response.get("usage")
                message["_finish_reason"] = response["choices"][0].get("finish_reason")
                return message
        except Exception as e:
            last = f"{type(e).__name__}: {str(e)[:200]}"
            time.sleep(3 + 5 * attempt)
    raise RuntimeError(f"模型接口连续失败：{last}")


def strip_think(text: str | None) -> str:
    return re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()


TOOLS_SYS = FC_SYS + """
步骤：先用 kg_search 检索（问数值界限加 types="Threshold,Obligation"，问案例加 types="Incident,PenaltyCase"；问题点了文件名时看返回的“涉及的文件”）；
对要引用的条款用 cite 取原文；问“违反了怎么罚”时用 kg_node 看义务的罚则关系（penalized_by）再 cite；问某段事实违反哪条时用 violation_determine。"""
PACK_SYS = FC_SYS.replace("一般不超过 500 字。", "不得为控制字数遗漏必须写的内容。") + """
步骤：把用户问题原话交给 regulation_lookup，逐条写全“作答要点”中“必须写”的内容，罚则各档不得遗漏；“可以补充”按需选用，清单之外的内容不要写。需要某条完整原文时再用 cite。名字里带“当天不适用”的那组规定只用来讲新旧区别。"""
WEB_SYS = CLOSED_SYS + "\n你可以联网搜索和打开网页来查证，回答里要写出文件名和条款号。"
WEBPACK_SYS = PACK_SYS + "\n另外可以联网搜索补充，你可以自行决定使用哪些工具。"

PLAN_SYS = """把问题拆成 1 至 4 个各自需要一处原文支撑的检索点。涉及处罚、时间先后或案例时，将相应的点单独列出。每条用法规里可能出现的说法写成短语，保留问题给出的适用条件，不要照抄口语或预设答案。只输出 JSON 字符串数组，不回答问题。"""


PLAN_FORMAT = {"type": "json_schema", "json_schema": {"name": "retrieval_plan", "schema": {
    "type": "array", "minItems": 1, "maxItems": 4, "items": {"type": "string", "minLength": 1},
}}}


def thinking_exhausted(message: dict[str, Any], usage: dict[str, Any] | None, limit: int | None) -> bool:
    content = message.get("content") or ""
    thinking_only = content.lstrip().startswith("<think>") and "</think>" not in content
    if message.get("tool_calls") or (not thinking_only and strip_think(content)):
        return False
    tokens = (usage or {}).get("completion_tokens")
    reached_limit = message.get("_finish_reason") == "length" or (
        limit is not None and isinstance(tokens, int) and tokens >= limit
    )
    return reached_limit and bool(message.get("reasoning_content") or message.get("reasoning")
                                  or thinking_only or "<think>" in content)


def parse_plan(content: str | None) -> list[str] | None:
    try:
        entries = json.loads(strip_think(content))
    except ValueError:
        return None
    if not isinstance(entries, list) or not 1 <= len(entries) <= 4:
        return None
    if not all(isinstance(item, str) and item.strip() for item in entries):
        return None
    return [item.strip() for item in entries]


class Runner:
    def __init__(self, a: argparse.Namespace) -> None:
        self.a = a
        self.key = os.environ.get(a.key_env) if a.key_env else None
        self.store = Store()
        build(self.store, ROOT / "data/seed", Path(a.raw))
        self.svc = Service(self.store)
        if a.mode == "rag":
            self.chunks: dict[str, str] = {}
            for n in self.store.nodes("Clause"):
                if n.props.get("text"):
                    self.chunks[n.node_id] = f"【{n.label}】{n.props['text'][:900]}"
            for t in ("PenaltyCase", "Incident"):
                for n in self.store.nodes(t):
                    body = n.props.get("facts") or n.props.get("summary") or ""
                    self.chunks[n.node_id] = f"【案例 {n.label}】{str(body)[:600]}"
            self.index = BM25({k: grams(v) for k, v in self.chunks.items()})
        self.svc.today = TODAY
        if getattr(a, "embed", False):
            from shenru.embed import VectorIndex
            self.svc.vectors = VectorIndex(self.store)
            self.svc.vectors._sync()  # 并发作答前只构建一次 CPU 索引，避免各线程重复初始化。
        self.system = {"closed": CLOSED_SYS, "rag": RAG_SYS, "tools": TOOLS_SYS, "pack": PACK_SYS,
                       "web": WEB_SYS, "webpack": WEBPACK_SYS}[a.mode]
        self.tools = [PACK_TOOL, TOOLS[1]] if a.mode in ("pack", "webpack") else TOOLS
        if a.mode in ("web", "webpack"):
            self.web = WebTools(key_env=getattr(a, "web_key_env", "DEEPSEEK_API_KEY"))
            self.tools = WEB_TOOLS if a.mode == "web" else self.tools + WEB_TOOLS

    def call_tool(self, name: str, args: dict[str, Any]) -> str:
        try:
            if name in ("web_search", "web_open"):
                if not hasattr(self, "web"):
                    raise ValueError("当前方式没有联网工具")
                out = self.web.search(args.get("query", "")) if name == "web_search" else self.web.open(args.get("url", ""))
                return json.dumps(out, ensure_ascii=False)
            elif self.a.mode == "web":
                raise ValueError("web 方式只允许联网工具")
            elif name == "regulation_lookup":
                options = {k: args[k] for k in ("queries", "budget") if k in args}
                out = self.svc.regulation_lookup(args.get("question", ""), args.get("date") or None, args.get("industry") or None, **options)
            elif name == "kg_search":
                types = [t.strip() for t in (args.get("types") or "").split(",") if t.strip()] or None
                out = self.svc.kg_search(args.get("query", ""), args.get("date") or None, types)
            elif name == "cite":
                out = self.svc.cite(args.get("anchor_id", ""))
            elif name == "kg_node":
                out = self.svc.kg_node(args.get("node_id", ""))
            elif name == "violation_determine":
                out = self.svc.violation_determine(args.get("facts", ""), args.get("date") or None, args.get("industry") or None)
            else:
                out = {"错误": f"没有这个工具：{name}"}
        except Exception as e:
            out = {"错误": f"{type(e).__name__}: {e}"}
        serialized = json.dumps(out, ensure_ascii=False)
        return serialized if self.a.mode == "pack" else serialized[:8000]

    def answer(self, q: dict[str, Any]) -> dict[str, Any]:
        t0 = time.time()
        a = self.a
        calls: list[dict[str, Any]] = []
        tool_results: list[dict[str, str]] = []
        usage: list[dict[str, Any] | None] = []
        check_seconds = 0.0
        plan = None

        retry_count = 0
        options = getattr(a, "extra_body", None)

        def no_thinking():
            return chat_options(resolve_backend(getattr(a, "backend", None)), "none", options)

        def request(messages, tools=None, *, body=options):
            kwargs = {} if body is None else {"extra_body": body}
            result = chat(a.base, a.model, self.key, messages, tools, **kwargs)
            usage.append(result.pop("_usage", None))
            return result

        def retry_if_needed(message, messages, tools=None):
            nonlocal retry_count
            if (getattr(a, "empty_retry", False) and not retry_count
                    and thinking_exhausted(message, usage[-1], (options or {}).get("max_tokens"))):
                retry_count += 1
                return request(messages, tools, body=no_thinking())
            return message

        def answer_text(messages):
            return strip_think(retry_if_needed(request(messages), messages).get("content"))

        try:
            if a.mode == "pack" and getattr(a, "plan", False):
                start = time.perf_counter()
                body = {**no_thinking(), "response_format": PLAN_FORMAT} if getattr(a, "plan_structured", False) else options
                message = request([{"role": "system", "content": PLAN_SYS},
                                   {"role": "user", "content": q["question"]}], body=body)
                content = message.get("content")
                plan = {"queries": parse_plan(content), "output": content,
                        "seconds": round(time.perf_counter() - start, 3), "usage": usage[-1]}
            if a.mode == "closed":
                text = answer_text([{"role": "system", "content": self.system},
                                                                    {"role": "user", "content": q["question"]}])
            elif a.mode == "rag":
                sc = self.index.scores(grams(q["question"]))
                top = sorted(sc.items(), key=lambda x: -x[1])[:8]
                ctx = "\n\n".join(self.chunks[k] for k, _ in top)
                calls = [{"retrieved": [k for k, _ in top]}]
                text = answer_text([
                    {"role": "system", "content": self.system},
                    {"role": "user", "content": f"资料：\n{ctx}\n\n问题：{q['question']}"}])
            else:
                msgs: list[dict[str, Any]] = [{"role": "system", "content": self.system}, {"role": "user", "content": q["question"]}]
                text = ""
                for _ in range(a.max_steps):
                    m = request(msgs, self.tools)
                    tcs = m.get("tool_calls") or []
                    if plan is not None and not calls and not any(
                        tc["function"]["name"] == "regulation_lookup" for tc in tcs
                    ):
                        tcs = [{"id": "plan_lookup", "type": "function", "function": {
                            "name": "regulation_lookup", "arguments": json.dumps({"question": q["question"]}, ensure_ascii=False)}}]
                    if not tcs:
                        m = retry_if_needed(m, msgs, self.tools)
                        tcs = m.get("tool_calls") or []
                    if not tcs:
                        text = strip_think(m.get("content"))
                        break
                    assistant = {"role": "assistant", "content": m.get("content") or "", "tool_calls": tcs}
                    # DeepSeek 思考模式的工具后续轮次要求原样回传推理内容。
                    if a.model.startswith("deepseek") and "reasoning_content" in m:
                        assistant["reasoning_content"] = m["reasoning_content"]
                    msgs.append(assistant)
                    for tc in tcs:
                        fn = tc["function"]
                        try:
                            args = json.loads(fn.get("arguments") or "{}") if isinstance(fn.get("arguments"), str) else (fn.get("arguments") or {})
                        except json.JSONDecodeError:
                            args = {}
                        if fn["name"] == "regulation_lookup" and a.mode == "pack":
                            if plan is not None:
                                if not any(c["tool"] == fn["name"] for c in calls):
                                    args["question"] = q["question"]
                                if plan["queries"]:
                                    args["queries"] = plan["queries"]
                            if getattr(a, "pack_budget", None) is not None:
                                args["budget"] = a.pack_budget
                            if plan is not None or "budget" in args:
                                fn["arguments"] = json.dumps(args, ensure_ascii=False)
                        out = self.call_tool(fn["name"], args)
                        record = {"tool": fn["name"], "args": args, "chars": len(out)}
                        if fn["name"] in ("web_search", "web_open"):
                            record["result"] = json.loads(out)
                            if fn["name"] == "web_open" and "text" in record["result"]:
                                page = record["result"].pop("text")
                                record["result"].update(text_chars=len(page),
                                    text_sha256=hashlib.sha256(page.encode("utf-8")).hexdigest(),
                                    excerpt=page[:400])
                        calls.append(record)
                        tool_results.append({"tool": fn["name"], "result": out})
                        msgs.append({"role": "tool", "tool_call_id": tc.get("id", ""), "content": out})
                else:       # 步数用完还在调工具：要求它就已有信息作答
                    msgs.append({"role": "user", "content": "请根据已经查到的内容直接回答，不要再调用工具。"})
                    text = answer_text(msgs)
            if not text and not getattr(a, "self_check", False):
                raise RuntimeError("模型未返回非空回答")
            first_seconds = time.time() - t0
            first_usage = list(usage)
            check_skipped = None
            checklists = []
            for item in tool_results:
                if item["tool"] == "regulation_lookup":
                    try:
                        checklist = json.loads(item["result"]).get("作答要点")
                    except (ValueError, AttributeError):
                        checklist = None
                    if isinstance(checklist, dict) and isinstance(checklist.get("必须写"), list) and isinstance(checklist.get("可以补充"), list):
                        checklists.append(checklist)
            if a.mode == "pack" and getattr(a, "self_check", False) and not checklists:
                check_skipped = "工具返回中没有有效作答要点"
            if a.mode == "pack" and getattr(a, "self_check", False) and not text:
                check_skipped = "没有初稿"
            if a.mode == "pack" and getattr(a, "self_check", False) and text and checklists:
                check_start = time.time()
                check_messages = [
                    {"role": "system", "content": "只依据提供的作答要点核对回答，不使用外部知识。对照必须写检查遗漏，并删除清单之外的内容；有问题则修正，否则原样输出回答。"},
                    {"role": "user", "content": json.dumps({"问题": q["question"], "作答要点": checklists, "初稿": text}, ensure_ascii=False)},
                ]
                text = answer_text(check_messages)
                check_seconds = time.time() - check_start
            result = {"id": q["id"], "answer": text, "seconds": round(time.time() - t0, 1), "tool_calls": calls}
            if a.mode == "pack":
                result["usage"] = usage
                result["tool_results"] = tool_results
                if plan is not None:
                    result["plan"] = plan
            if a.mode == "pack" and getattr(a, "self_check", False):
                result["self_check"] = {"answer_seconds": round(first_seconds, 3), "check_seconds": round(check_seconds, 3),
                                        "answer_usage": first_usage, "check_usage": usage[len(first_usage):], "skipped": check_skipped}
        except Exception as e:
            result = {"id": q["id"], "answer": "", "seconds": round(time.time() - t0, 1), "tool_calls": calls, "error": str(e)[:300]}
            if a.mode == "pack":
                result.update(usage=usage, tool_results=tool_results)
                if plan is not None:
                    result["plan"] = plan
        if getattr(a, "plan", False) or getattr(a, "empty_retry", False):
            result.update(plan_parseable=bool(plan and plan["queries"]), empty_retry_count=retry_count)
        return result


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["closed", "rag", "tools", "pack", "web", "webpack"], required=True)
    ap.add_argument("--base", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--key-env")
    ap.add_argument("--name", required=True, help="这次运行的名字，回答写到 eval/results/e5-answers-<name>.jsonl")
    ap.add_argument("--gold", default=str(ROOT / "data/eval/e5_qa.jsonl"))
    ap.add_argument("--out-dir", type=Path, default=ROOT / "eval/results", help="回答与运行元信息的保存目录")
    ap.add_argument("--raw", default=str(ROOT / "data/raw"))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--concurrency", type=int, default=1)
    ap.add_argument("--max-steps", type=int, help="默认原有方式 6 步，联网方式 10 步")
    ap.add_argument("--web-key-env", default="DEEPSEEK_API_KEY")
    ap.add_argument("--self-check", action="store_true", help="pack 作答后对照工具返回自查一次（默认关闭）")
    ap.add_argument("--plan", action="store_true", help="先用作答模型规划检索点")
    ap.add_argument("--plan-structured", action="store_true", help="用结构化输出规划检索点，并关闭本轮思考")
    ap.add_argument("--empty-retry", action="store_true", help="思考耗尽额度且正文为空时关闭思考重答一次")
    ap.add_argument("--pack-budget", type=int, help="依据包字符上限，默认 8500")
    ap.add_argument("--embed", action="store_true", help="工具侧开启向量融合检索（tools / pack 方式）")
    ap.add_argument("--backend", help="推理后端，默认取 SHENRU_LLM_BACKEND 或 ollama")
    ap.add_argument("--reasoning-effort", help="思考设置（none / low / medium / high），按后端转换")
    ap.add_argument("--max-tokens", type=int, help="单次输出上限")
    a = ap.parse_args()
    if a.plan_structured:
        a.plan = True
    if a.self_check and a.mode != "pack":
        ap.error("--self-check 仅支持 pack 模式")
    if (a.plan or a.pack_budget is not None) and a.mode != "pack":
        ap.error("--plan 和 --pack-budget 仅支持 pack 模式")
    if a.pack_budget is not None and a.pack_budget < 2:
        ap.error("--pack-budget 至少为 2 个字符")
    if a.max_steps is None:
        a.max_steps = 10 if a.mode in ("web", "webpack") else 6
    started = datetime.now().astimezone().isoformat()
    try:
        backend = resolve_backend(a.backend)
        extra_body = chat_options(backend, a.reasoning_effort or None, EXTRA_BODY)
    except ValueError as exc:
        ap.error(str(exc))
    if a.max_tokens:
        extra_body["max_tokens"] = a.max_tokens
    qs = [json.loads(ln) for ln in Path(a.gold).read_text(encoding="utf-8-sig").splitlines() if ln.strip()][: a.limit]
    a.out_dir.mkdir(parents=True, exist_ok=True)
    out = a.out_dir / f"e5-answers-{a.name}.jsonl"
    done = {}
    if out.exists():        # 断点续跑：已有回答（且没出错）的题不重跑
        for ln in out.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                r = json.loads(ln)
                if r.get("answer"):
                    done[r["id"]] = r
    todo = [q for q in qs if q["id"] not in done]
    if not todo:
        print(f"{a.mode} / {a.model}：{len(qs)} 题均已有回答，保留原文件和运行时间。", flush=True)
        return
    a.extra_body = extra_body
    r = Runner(a)
    if a.embed:
        # 在并发作答前完成共享向量索引构建，避免首次查询同时写 SQLite。
        r.svc.vectors._sync()
    print(f"{a.mode} / {a.model}：共 {len(qs)} 题，已有 {len(done)}，待答 {len(todo)}", flush=True)
    with ThreadPoolExecutor(max_workers=a.concurrency) as ex:
        for i, res in enumerate(ex.map(r.answer, todo), 1):
            done[res["id"]] = res
            if i % 10 == 0 or res.get("error"):
                print(f"  {i}/{len(todo)} {res['id']} {res['seconds']}s {res.get('error', '')}", flush=True)
            out.write_text("\n".join(json.dumps(done[q["id"]], ensure_ascii=False) for q in qs if q["id"] in done) + "\n", encoding="utf-8")
    meta = {"mode": a.mode, "model": a.model, "base": a.base, "embed": bool(a.embed), "self_check": bool(a.self_check), **extra_body, "n": len(done), "errors": sum(1 for x in done.values() if x.get("error"))}
    meta.update(started=started, finished=datetime.now().astimezone().isoformat(), raw=a.raw,
                temperature=0, max_steps=a.max_steps, concurrency=a.concurrency,
                backend=backend, thinking=a.reasoning_effort or ("按附加参数" if "chat_template_kwargs" in extra_body else "provider_default"),
                web_backend="deepseek-search-fetch" if a.mode in ("web", "webpack") else None)
    if a.plan or a.pack_budget is not None:
        meta.update(plan=a.plan, plan_prompt=PLAN_SYS if a.plan else None, pack_budget=a.pack_budget or 8500)
    if a.plan_structured or a.empty_retry:
        meta.update(plan_structured=a.plan_structured, empty_retry=a.empty_retry)
    (a.out_dir / f"e5-answers-{a.name}.meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    print(meta)


if __name__ == "__main__":
    main()
