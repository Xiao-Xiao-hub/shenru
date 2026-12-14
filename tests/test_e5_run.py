import argparse
import json

import pytest

from eval import e5_run as run


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.setattr(run, "build", lambda *args: None)
    return lambda mode: run.Runner(argparse.Namespace(
        mode=mode, key_env=None, raw="unused", embed=False,
        base="https://example.test", model="deepseek-flash", max_steps=2,
    ))


def test_modes_keep_existing_prompts_and_tools(runner):
    for mode, prompt in [("closed", run.CLOSED_SYS), ("rag", run.RAG_SYS),
                         ("tools", run.TOOLS_SYS), ("pack", run.PACK_SYS)]:
        r = runner(mode)
        assert r.system == prompt
        assert r.tools == ([run.PACK_TOOL, run.TOOLS[1]] if mode == "pack" else run.TOOLS)
    assert {x["name"] for x in runner("web").tools} == {"web_search", "web_open"}
    assert {x["name"] for x in runner("webpack").tools} == {"web_search", "web_open", "regulation_lookup", "cite"}


def test_web_records_results_and_preserves_reasoning(runner, monkeypatch):
    r = runner("web")
    r.a.max_steps = 3
    monkeypatch.setattr(r.web, "search", lambda query: {"query": query, "results": [{"url": "https://example.test/source"}]})
    monkeypatch.setattr(r.web, "open", lambda url: {"url": url, "text": "正文" * 1000})
    seen = []

    def chat(base, model, key, messages, tools=None):
        seen.append(list(messages))
        if len(seen) == 1:
            return {"reasoning_content": "查证", "tool_calls": [{"id": "t1", "function": {
                "name": "web_search", "arguments": '{"query":"有限空间"}'}}]}
        if len(seen) == 2:
            return {"tool_calls": [{"id": "t2", "function": {
                "name": "web_open", "arguments": '{"url":"https://example.test/source"}'}}]}
        return {"content": "依据查证作答"}

    monkeypatch.setattr(run, "chat", chat)
    answer = r.answer({"id": "Q001", "question": "测试问题"})
    assert answer["answer"] == "依据查证作答"
    assert answer["tool_calls"][0]["result"]["results"][0]["url"] == "https://example.test/source"
    assert seen[1][2]["reasoning_content"] == "查证"
    page = answer["tool_calls"][1]["result"]
    assert page["text_chars"] == 2000 and len(page["text_sha256"]) == 64
    assert len(page["excerpt"]) == 400 and "text" not in page
    assert json.loads(seen[2][5]["content"])["text"] == "正文" * 1000
    assert "错误" in json.loads(r.call_tool("regulation_lookup", {"question": "测试"}))


def test_web_failure_is_auditable(runner, monkeypatch):
    r = runner("web")
    monkeypatch.setattr(r.web, "open", lambda url: (_ for _ in ()).throw(RuntimeError("读取失败")))
    assert "读取失败" in json.loads(r.call_tool("web_open", {"url": "https://example.test"}))["错误"]


def test_empty_answer_records_reason(runner, monkeypatch):
    monkeypatch.setattr(run, "chat", lambda *args: {"content": ""})
    assert runner("closed").answer({"id": "Q001", "question": "测试"})["error"] == "模型未返回非空回答"
