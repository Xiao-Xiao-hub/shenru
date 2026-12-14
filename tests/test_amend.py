from conftest import SEED, load_job

from shenru.api import Service
from shenru.evolve.amend import amendment_ops, parse_decision
from shenru.reason.check import check_job

DECISION = (SEED / "norms/NPCSC-20261106-amendment.md").read_text(encoding="utf-8-sig")


def test_parse_real_decision_for_work_safety_law():
    r = parse_decision(DECISION, "中华人民共和国安全生产法")
    assert r["unparsed"] == [] and r["effective_hint"] == "本决定自公布之日起施行。"
    assert r["changes"] == [{"action": "replace", "article": 8, "para": 1,
                             "new_text": "国务院和县级以上地方各级人民政府应当将安全生产工作纳入国民经济和社会发展规划。",
                             "source": r["changes"][0]["source"]}]


def test_parse_other_patterns_in_same_decision():
    wet = parse_decision(DECISION, "中华人民共和国湿地保护法")["changes"]
    assert [c["action"] for c in wet] == ["substitute", "replace", "delete", "delete"]
    assert wet[2] == {"action": "delete", "article": 34, "para": 1, "source": "（三）删去第三十四条第一款。"}
    island = parse_decision(DECISION, "中华人民共和国海岛保护法")["changes"]
    assert island[0]["new_text"].count("\n") == 1          # 修改后的条文有两款


def test_real_amendment_applied_and_no_conclusion_is_affected(full):
    api = Service(full)
    jid = load_job(full)
    assert check_job(full, jid)["decision"] == "可作业"
    changes = parse_decision(DECISION, "中华人民共和国安全生产法")["changes"]
    ops, obligations = amendment_ops(full, "WSL-2021", changes, "2026-11-06")
    assert obligations == []                                 # 没有任何义务以第八条第一款为依据
    cs = api.update_propose("全国人大常委会 2026-11-06 修改决定", "安全生产法第八条第一款修改", ops)
    res = api.update_apply(cs["变更集"], "安全主管")
    assert res["需要重算"] == [] and res["结论变化"] == []
    old, new = full.get_node("WSL-2021#A8.P1"), full.get_node("WSL-2021#A8.P1@20261106")
    assert old.valid_to == "2026-11-06" and new.valid_from == "2026-11-06"
    assert "纳入国民经济和社会发展规划" in new.props["text"] and "制定安全生产规划" in old.props["text"]
    # 按日期检索：修改前后各自拿到当时有效的那一版
    before = api.kg_search("安全生产规划 国民经济和社会发展规划", date="2026-11-05", types=["Clause"])["结果"]
    after = api.kg_search("安全生产规划 国民经济和社会发展规划", date="2026-11-07", types=["Clause"])["结果"]
    assert "WSL-2021#A8.P1" in [r["编号"] for r in before] and "WSL-2021#A8.P1@20261106" not in [r["编号"] for r in before]
    assert "WSL-2021#A8.P1@20261106" in [r["编号"] for r in after] and "WSL-2021#A8.P1" not in [r["编号"] for r in after]


def test_amending_a_clause_that_obligations_rely_on_flags_them(full):
    ops, obligations = amendment_ops(full, "MEM13-2023", [{"action": "substitute", "article": 9, "para": 1,
                                                          "old": "每年至少组织一次", "new": "每半年至少组织一次", "source": "（假设）"}], "2027-01-01")
    assert obligations == ["OB.MEM13-2023.A9.P1"]
    assert any(o["op"] == "upsert_node" and "每半年至少组织一次" in o["node"]["props"]["text"] for o in ops)
