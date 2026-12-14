from conftest import load_job

from shenru.api import Service
from shenru.onto.incidents import extract, ingest_reports, sectionize, similar_incidents

REPORT = """# 某食品有限公司“6·12”较大中毒窒息事故调查报告

2025年6月12日，某食品有限公司污水处理站发生一起中毒窒息事故，造成3人死亡。
一、事故基本情况
（一）事故单位概况
某食品有限公司，主要从事酱腌菜生产。
二、事故经过及救援情况
6月12日9时许，工人张某未经审批进入1号污水池清理淤泥，随即晕倒。班长李某、王某未采取任何防护措施，先后
下池盲目施救，也相继晕倒。
三、事故原因及性质
（一）直接原因
作业人员未进行通风和气体检测，未佩戴呼吸防护用品，进入硫化氢浓度超标的污水池作业；施救人员盲目施救导致伤亡扩大。
（二）间接原因
1.未对有限空间进行辨识，未建立有限空间管理台账。
2.未开展有限空间作业专题安全培训。上述行为违反了《工贸企业有限空间作业安全规定》第六条第一款、第九条第一款的规定。
四、事故责任认定及处理建议
建议依据《工贸企业有限空间作业安全规定》第二十条第（一）项对该公司给予行政处罚。
五、事故防范和整改措施
加强安全培训。
"""
ROW = {"id": "R9001", "title": "某食品有限公司“6·12”较大中毒窒息事故调查报告", "incident_date": "2025-06-12",
       "report_kind": "调查报告", "deaths": 3, "industry": "工贸-轻工"}


def test_sectionize_roles_and_dewrap():
    paras = sectionize(REPORT)
    role = lambda start: next(p["role"] for p in paras if p["text"].startswith(start))
    assert role("6月12日9时许") == "narrative" and role("作业人员未进行通风") == "cause" and role("加强安全培训") == "measures"
    narrative = next(p for p in paras if p["role"] == "narrative")
    assert "先后下池盲目施救" in narrative["text"]            # 折行已接回
    assert next(p for p in paras if p["text"].startswith("1.未对有限空间"))["h2"] == "间接原因"


def test_rule_extraction_of_attributes_and_findings():
    x = extract(ROW, REPORT)
    assert x["space_type"] == "污水池" and x["activity"][0] == "清淤" and "硫化氢" in x["gas"] and x["blind_rescue"] is True
    kinds = {f["cause_kind"]: f["elements"] for f in x["findings"]}
    assert "直接原因" in kinds and "辨识台账" in [e for f in x["findings"] for e in f["elements"]]
    assert "加强安全培训" not in " ".join(f["text"] for f in x["findings"])      # 整改措施不是调查认定


def test_ingest_links_incident_to_clauses_in_force_and_findings_are_candidates(full):
    v = full.new_version("t", "事故")
    stats = ingest_reports(full, v, [ROW], {"R9001": REPORT})
    full.db.commit()
    assert stats["incidents"] == 1 and stats["resolved"] == 3
    assert {e.dst for e in full.edges(src="INC.R9001", rel="violates")} == {"MEM13-2023#A6.P1", "MEM13-2023#A9.P1", "MEM13-2023#A20.P1.I1"}
    f = full.nodes("Finding")
    assert f and all(n.status == "candidate" for n in f)
    assert full.get_anchor(full.provenance(f[0].node_id)[0]["anchor_id"])["locator"]["role"] == "cause"


def test_job_check_brings_up_similar_incident_for_the_same_element_and_space(full):
    v = full.new_version("t", "事故")
    ingest_reports(full, v, [ROW], {"R9001": REPORT})
    full.db.commit()
    assert similar_incidents(full, ["辨识台账"], "污水池")[0]["同类空间"] is True

    def bad(f):
        f["ledger"]["entries"].pop(0)
    rep = Service(full).job_check(load_job(full, mutate=bad))
    item = next(x for x in rep["明细"] if x["义务"] == "OB.GB46768-2025.4.1.1")
    assert item["相似事故"][0]["事故"] == "INC.R9001" and item["相似事故"][0]["状态"] == "待确认"


def test_tag_findings_reads_report_wording_sentence_by_sentence():
    from shenru.onto.schema import tag_findings
    t = "未按照“先通风、再检测、后作业”的原则进入污水处理池进行清理作业；未佩戴隔离式呼吸器。"
    assert {"通风", "气体检测", "环境判定", "个体防护"} <= set(tag_findings(t))
    assert "隔离清除置换" not in tag_findings(t)            # “隔离式呼吸器”不是隔离措施
    # 预案和演练是“应急预案演练”，不是“应急救援”；盲目施救才是“应急救援”
    assert set(tag_findings("未制定有限空间作业应急救援预案，未组织演练。")) == {"应急预案演练"}
    assert "应急救援" in tag_findings("现场人员未采取任何防护措施盲目施救，造成事故扩大。")
    # 没有“没做到”的语气就不算认定
    assert tag_findings("事故发生后，公司立即组织人员通风、检测并开展救援。") == {}


def test_bold_and_third_level_headings_and_regulator_paragraphs():
    text = "\n".join([
        "**四、事故发生原因和事故性质**", "1．直接原因", "张某未进行气体检测即进入污水池作业，吸入硫化氢中毒。",
        "2．间接原因", "某公司未对作业人员进行有限空间作业安全培训，未安排监护人员。",
        "**五、责任认定及处理建议**", "某镇人民政府履行属地监管职责不到位，未督促企业开展隐患排查。",
        "某公司未制定有限空间作业审批制度，对事故负有责任。",
    ])
    paras = sectionize(text)
    assert [p["role"] for p in paras] == ["cause", "cause", "responsibility", "responsibility"]
    assert [p["h2"] for p in paras[:2]] == ["直接原因", "间接原因"]
    fs = extract({"title": "某公司污水池中毒事故调查报告"}, text)["findings"]
    assert [f["cause_kind"] for f in fs] == ["直接原因", "间接原因", "监管问题", "管理问题"]
    assert fs[0]["elements"] == ["气体检测", "环境判定"] and set(fs[1]["elements"]) == {"安全培训", "安全监护"}
    assert fs[2]["elements"] == [] and "作业审批" in fs[3]["elements"]
