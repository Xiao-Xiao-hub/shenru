from shenru.api import Service
from shenru.onto.cases import act_date, ingest_penalties
from shenru.reason.violation import ViolationEngine, article_of, propose_alignments

ROWS = [
    {"id": "T1", "title": "某食品公司未设置警示标志案", "facts": "2022年5月10日，执法人员检查发现该公司污水池出入口未设置明显的有限空间安全警示标志。",
     "violated_clauses": [{"law": "工贸企业有限空间作业安全管理与监督暂行规定", "article": "第十九条第（二）项"}],
     "penalty_basis": [{"law": "工贸企业有限空间作业安全管理与监督暂行规定", "article": "第二十八条第（一）项"}]},
    {"id": "T2", "title": "某纸业公司未辨识有限空间案", "facts": "2023年3月2日，检查发现该公司未对纸浆池等有限空间进行辨识，未建立有限空间管理台账。",
     "violated_clauses": [{"law": "工贸企业有限空间作业安全管理与监督暂行规定", "article": "第七条"}],
     "penalty_basis": [{"law": "危险化学品安全管理条例", "article": "第八十条"}]},
]


def with_cases(full):
    v = full.new_version("t", "案例")
    stats = ingest_penalties(full, v, ROWS)
    full.db.commit()
    return stats


def test_act_date_prefers_the_date_written_in_facts():
    assert act_date({"facts": "2021年3月15日，光明区应急管理局……", "decision_date": "2021-04-06"}) == ("2021-03-15", "facts")
    assert act_date({"facts": "检查发现……", "decision_date": "2021-04-06"}) == ("2021-04-06", "decision")
    assert article_of("MEM13-2023#A19.P1.I1") == "MEM13-2023#A19" and article_of("WSL-2021#A8.P1@20261106") == "WSL-2021#A8"


def test_ingest_resolves_to_clause_in_force_and_keeps_unresolved(full):
    assert with_cases(full) == {"cases": 2, "citations": 4, "resolved": 3, "not_in_force": 0}
    assert [e.dst for e in full.edges(src="PC.T1", rel="violates")] == ["SAWS59-2015#A19.P1.I2"]
    assert full.get_node("PC.T2").props["unresolved"] == [{"rel": "cites_basis", "law": "危险化学品安全管理条例",
                                                           "article": "第八十条", "reason": "这部规定未入库"}]


def test_only_clauses_in_force_on_the_act_date_are_returned(full):
    with_cases(full)
    eng = ViolationEngine(full)
    fact = "检查发现该企业发酵池出入口未设置有限空间安全警示标志"
    new = eng.determine(fact, "2025-06-01")
    old = eng.determine(fact, "2022-06-01")
    assert new["violations"][0]["clause"] == "MEM13-2023#A11" and "SAWS59-2015" not in new["documents"]
    assert old["violations"][0]["clause"] == "SAWS59-2015#A19" and "MEM13-2023" not in old["documents"]
    assert new["violations"][0]["penalty_basis"] == ["MEM13-2023#A19.P1.I1"]          # 罚则来自图谱关系


def test_old_regime_case_supports_new_regime_clause_through_alignment(full):
    with_cases(full)
    fact = "检查发现该公司没有辨识厂内的有限空间，也没有台账"
    hit = ViolationEngine(full).determine(fact, "2025-06-01")["violations"][0]
    assert hit["clause"] == "MEM13-2023#A6"
    assert any(c["case"] == "PC.T2" and "对齐" in c["how"] for c in hit["similar_cases"])
    off = ViolationEngine(full, use_alignment=False).determine(fact, "2025-06-01")["violations"][0]
    assert off["similar_cases"] == []                                                   # 不迁移时旧案例用不上


def test_alignment_candidates_are_pending_review(full):
    edges = {e.src: e for e in propose_alignments(full, "SAWS59-2015", "MEM13-2023")}
    assert edges["SAWS59-2015#A7"].dst == "MEM13-2023#A6" and edges["SAWS59-2015#A7"].status == "candidate"


def test_api_output_is_readable_and_says_it_is_advice(full):
    with_cases(full)
    out = Service(full).violation_determine("未设置有限空间安全警示标志", "2025-06-01")
    v = out["认定"][0]
    assert v["违反的条款"]["名称"].endswith("第十一条") and v["罚则"][0]["来源"] == "图谱中的罚则关系"
    assert "不是处罚决定" in out["说明"]


def test_history_split_excludes_unknown_and_late_publication_dates():
    from eval.e1_violation import split_cases
    from shenru.store import Node

    cases = {cid: Node(cid, "PenaltyCase", cid, {"date": date, "date_source": source})
             for cid, date, source in [("旧案", "2023-12-31", "publish"), ("新案", "2024-01-01", "facts"),
                                       ("晚公开", "2024-01-01", "publish"), ("缺日期", None, "publish")]}
    assert split_cases(cases, "2024-01-01", "strict") == (["新案"], {"旧案"})
    assert split_cases(cases, "2024-01-01", "legacy") == (["新案"], {"旧案", "晚公开", "缺日期"})
