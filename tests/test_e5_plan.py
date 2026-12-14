"""直连规划只读取问题，记录用量，解析失败仍可按原问检索。"""
import argparse
import json

import pytest

from eval import e5_run


@pytest.mark.parametrize(("content", "expected"), [
    ('["核查主体", "实施时点"]', ["核查主体", "实施时点"]),
    ('[""]', None), ('["甲","乙","丙","丁","戊"]', None),
    ("这不是数组", None), ('{"queries":["甲"]}', None),
])
def test_plan_lookup(monkeypatch, content, expected):
    monkeypatch.setattr(e5_run, "build", lambda *args: None)
    runner = e5_run.Runner(argparse.Namespace(
        mode="pack", key_env=None, raw="unused", base="test", model="同一模型",
        max_steps=2, plan=True, pack_budget=16000))
    calls = []
    def chat(base, model, key, messages, tools=None):
        calls.append((model, messages.copy(), tools))
        if len(calls) == 1:
            return {"content": content, "_usage": {"prompt_tokens": 10, "completion_tokens": 6}}
        if len(calls) == 2:
            return {"tool_calls": [{"id": "x", "type": "function", "function": {
                "name": "regulation_lookup", "arguments": '{"question":"模型改写的查法","date":"2019-01-01"}'}}]}
        return {"content": "已根据依据作答"}
    monkeypatch.setattr(e5_run, "chat", chat)
    monkeypatch.setattr(runner.svc, "regulation_lookup", lambda question, date, industry, **opts:
                        {"测试输入": [question, date, industry, opts]})
    row = runner.answer({"id": "合成", "question": "原问题", "answer": "不能进入请求的参考答案"})
    assert [model for model, _, _ in calls] == ["同一模型"] * 3
    _, messages, tools = calls[0]
    assert messages == [{"role": "system", "content": e5_run.PLAN_SYS}, {"role": "user", "content": "原问题"}]
    assert tools is None
    question, date, _, opts = json.loads(row["tool_results"][0]["result"])["测试输入"]
    assert question == "原问题" and date == "2019-01-01"
    assert opts == ({"budget": 16000, "queries": expected} if expected else {"budget": 16000})
    assert row["answer"] and row["plan"]["usage"] == row["usage"][0]
    assert row["plan"]["seconds"] >= 0 and row["plan"]["queries"] == expected
