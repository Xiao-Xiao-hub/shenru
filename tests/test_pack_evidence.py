from shenru.pack_evidence import CaseEvidence, case_intent, excerpt, expand_query, industry_text
from shenru.store import Node, Store


def test_aliases_keep_original_and_only_expand_matching_terms():
    q = "班组气检后整理台帐，怎样验收？"
    result = expand_query(q)
    assert result.startswith(q)
    assert "气体检测" in result and "台账" in result
    assert "完工验收" not in result


def test_combustible_gas_is_not_gas_industry():
    assert "燃气" not in industry_text("可燃气和可燃性气体浓度")
    assert "燃气企业" in industry_text("燃气企业检测可燃气")


def test_case_intent_separates_accidents_and_penalties():
    assert case_intent("有没有仓内窒息事故？调查发现什么？") == "Incident"
    assert case_intent("没设标志被罚的例子有哪些？") == "PenaltyCase"
    assert case_intent("发生事故时如何组织应急救援？") is None
    assert case_intent("有人出事了，现场人员怎样安排救援？") is None
    assert case_intent("发包项目出事故，现场协调是谁的职责？") is None


def test_excerpt_keeps_complete_penalty_and_condition():
    text = "该企业被检查。" + "其他情况已核实。" * 25 + "因多项违法合并处以九万元罚款。"
    result = excerpt(text, "多项违法合并罚款", 70)
    assert "因多项违法合并处以九万元罚款。" in result
    assert result.endswith("。")


def test_case_index_reads_full_report_and_penalty_result():
    s = Store()
    v = s.new_version("test", "案例原文检索")
    for nid, typ in (("INC.R0101", "Incident"), ("INC.R0102", "Incident"), ("PC.P0101", "PenaltyCase")):
        s.upsert_node(Node(nid, typ, "案例", {"facts": "未设警示", "penalty": "合并处罚三万元"}, status="confirmed"), v)
    s.put_asset("RPT-R0101", "事故调查报告", "调查甲")
    s.put_anchor("RPT-R0101#p0", "RPT-R0101", "para", "专家分析：仓内金属发生氧化，造成氧含量下降。", {"role": "cause"})
    s.put_asset("RPT-R0102", "事故调查报告", "调查乙")
    s.put_anchor("RPT-R0102#p0", "RPT-R0102", "para", "工人从高处跌落。", {"role": "cause"})
    index = CaseEvidence(s)
    assert index.rank("金属氧化导致缺氧的调查", "Incident")[0].node_id == "INC.R0101"
    assert index.rank("合并处罚三万元", "PenaltyCase")[0].node_id == "PC.P0101"
    rows = index.passages_for("INC.R0101", "金属氧化")
    assert rows[0]["锚点"] == "RPT-R0101#p0" and "氧含量下降" in rows[0]["原文"]


def test_case_explicit_amount_is_a_retrieval_constraint():
    s = Store()
    v = s.new_version("test", "金额线索")
    for nid, penalty in (("PC.P0101", "合并处以12万元罚款"), ("PC.P0102", "处以2万元罚款")):
        s.upsert_node(Node(nid, "PenaltyCase", "典型案例", {"facts": "未建立有限空间台账", "penalty": penalty}, status="confirmed"), v)
    assert CaseEvidence(s).rank("公布12万元的漏记台账案例", "PenaltyCase")[0].node_id == "PC.P0101"


def test_case_conjunctive_facts_are_not_satisfied_by_unrelated_penalty_quotes():
    s = Store()
    v = s.new_version("test", "并列事实")
    records = [("PC.P0101", "培训记录及监护职责均未落实", "依照培训条款处罚2万元"),
               ("PC.P0102", "只缺少警示", "处罚引文提及培训记录、监护职责等多种情形，处罚3万元")]
    for nid, facts, penalty in records:
        s.upsert_node(Node(nid, "PenaltyCase", "检查案例", {"facts": facts, "penalty": penalty}, status="confirmed"), v)
    assert CaseEvidence(s).rank("培训记录和监护职责同时有问题的案例", "PenaltyCase")[0].node_id == "PC.P0101"
