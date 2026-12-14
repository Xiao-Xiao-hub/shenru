from collections import Counter
from pathlib import Path

import pytest

from ops.finetune.dedup import Literal, corpus

BLIND = Path(__file__).resolve().parents[1] / "data/eval/blind"


@pytest.mark.skipif(not (BLIND / "e5_qa_blind_b.jsonl").exists(), reason="盲测 B 原题不随公开仓库分发")
def test_every_evaluation_row_is_blocked():
    entries = list(corpus())
    counts = Counter(e[0].split("/")[-1] for e in entries)
    assert counts == {
        "e2_gold.jsonl": 40,
        "e5_qa.jsonl": 120,
        "e5_qa_dev2.jsonl": 120,
        "e5_qa_heldout.jsonl": 60,
        "e5_qa_blind_a.jsonl": 56,
        "e5_qa_blind_b.jsonl": 42,
        "e5_qa_blind_a.original.jsonl": 60,
        "e5_qa_blind_b.original.jsonl": 44,
        "blind_b_candidates.jsonl": 144,
        "e5_qa_blind_c.jsonl": 61,          # 盲测 C：训练数据定稿后才出，也纳入隔离
        "e5_qa_blind_c.original.jsonl": 72,
        "e5_qa_blind_d.jsonl": 93,          # 盲测 D：第二轮训练数据定稿后才出
        "e5_qa_blind_d.original.jsonl": 120,
    }
    index = Literal(e[2] for e in entries)
    for path, ref, question in entries:
        assert index.match(question)[0] == "原题", (path, ref)


def test_literal_boundary_and_short_question():
    index = Literal(["abcdefghijklm", "短题"])
    assert index.match("X abcdefghijklm!")[0] == "13字重合"
    assert index.match("X abcdefghijkl!")[0] == ""
    assert index.match("短，题")[0] == "原题"


def test_native_tool_turns_retain_loss_boundary():
    from ops.finetune.convert import convert

    row = {
        "messages": [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"function": {"name": "cite", "arguments": '{"anchor_id":"demo"}'}}
                ],
            },
            {"role": "tool", "content": "测试观察"},
            {"role": "assistant", "content": "测试回答"},
        ]
    }
    swift = convert(row, "swift")["messages"]
    assert [m["role"] for m in swift] == ["tool_call", "tool_response", "assistant"]
    assert [m.get("loss") for m in swift] == [True, None, True]
    assert [m["from"] for m in convert(row, "factory")["conversations"]] == [
        "function_call",
        "observation",
        "gpt",
    ]


def test_unsupported_amount_and_refusal_addition_fail():
    from ops.finetune.raft import REFUSAL
    from ops.finetune.screen import checks

    row = {
        "answer": REFUSAL,
        "missing": True,
        "views": [{"result": {"原文": "十万元"}}],
        "plan": '["查询范围"]',
    }
    assert not checks(row)
    problems = checks(row | {"answer": REFUSAL + "罚200元。"})
    assert any("原值" in s for s in problems)
    assert any("固定模板" in s for s in problems)


def test_chinese_amount_has_a_left_boundary():
    from ops.finetune.screen import checks

    row = {
        "answer": "处罚十万元",
        "missing": False,
        "views": [{"result": {"原文": "二十万元"}}],
        "plan": '["罚款"]',
    }
    assert any("十万元" in s for s in checks(row))


def test_material_and_unit_changes_still_block_same_alarm_value():
    from ops.finetune.dedup import intent_keys

    gases = ["二甲苯", "甲苯", "苯"]
    assert intent_keys("二甲苯报警设定值，想查ppm", gases) == {"气体报警值:二甲苯"}
    assert not intent_keys("二甲苯存储桶的编号", gases)
