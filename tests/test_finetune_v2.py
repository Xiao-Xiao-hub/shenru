from ops.finetune.dedup import Literal
from ops.finetune.raft import REFUSAL
from ops.finetune.v1_grade import program
from ops.finetune.v2_boundary import quantities
from ops.finetune.v2_new import FILES, refs


def test_v2_refusal_rule_preserves_supported_partial_answer():
    row = {
        "question": "该案例记载了什么？",
        "plan": '["查询案例"]',
        "kind": "条款或数值",
        "source_ids": ["example"],
        "missing": False,
        "views": [{"result": {"原文": "未记载位置，记录了设备维护情况。"}}],
        "answer": "未找到具体位置，但记录了设备维护情况。",
    }
    assert not program(row, whole_refusal=True)
    assert program(row)
    assert program(row | {"answer": REFUSAL}, whole_refusal=True)


def test_v2_cutoff_compares_same_measurement():
    assert quantities("从业人员恰为一百人") & quantities("从业人员超过100人的")
    assert not quantities("十五日") & quantities("十五人")


def test_v2_permitted_reference_injections():
    records = refs()
    assert {r[0] for r in records} == set(FILES) and len(records) == 340
    index = Literal(r[2] for r in records)
    assert all(index.match(r[2])[0] == "原题" for r in records)
