from datetime import date

import pytest

from conftest import load_job
from shenru.api import Service
from shenru.evolve.impact import impact, reevaluate, verify_against_full
from shenru.reason.check import check_job, decide
from shenru.reason.violation import ViolationEngine
from shenru.store import Edge
from shenru.web.queries import Queries


@pytest.mark.parametrize("day,industry,reason", [
    ("2023-01-01", "轻工", "2024-01-01"),
    ("2026-06-03", "化工", "行业"),
    (None, "轻工", "未提供作业日期"),
])
def test_empty_coverage_across_reports_and_ledger(full, day, industry, reason):
    job = load_job(full, mutate=lambda f: f["job"].update(date=day, industry=industry))
    svc = Service(full)
    raw = svc.job_check(job)
    assert raw["结论"] == "无法判断" and not raw["明细"]
    assert reason in raw["说明"]
    if day == "2023-01-01":
        assert raw["依据文件"] and "2026-05-01" in raw["说明"]
    draft = svc.job_check_plain(job)["答复草稿"]
    assert raw["说明"] in draft and "材料里没有发现" not in draft
    assert raw["说明"] in Queries(svc).report(job)["结论说明"]
    decision, = full.conclusions(job)
    assert decision["status"] == "无法判断"
    deps = {(kind, key) for kind, key, _ in full.deps_of(decision["conclusion_id"])}
    assert {("fact", "job.date"), ("fact", "job.industry"), ("node", "DOC.GB46768-2025")} <= deps


@pytest.mark.parametrize("statuses", [[], ["not_applicable"], ["not_applicable", "needs_onsite"]])
def test_no_assessable_obligation(statuses):
    assert decide([{"severity": "blocking", "status": s} for s in statuses]) == "无法判断"


def test_scope_change_retires_and_restores_obligations(kg):
    job = load_job(kg)
    check_job(kg, job)
    for excluded, verdict in [(["轻工"], "无法判断"), ([], "可作业")]:
        doc = kg.get_node("DOC.GB46768-2025")
        old = kg.current_version()
        v = kg.new_version("测试", "调整适用范围")
        doc.props["scope_excluded"] = excluded
        kg.upsert_node(doc, v)
        reevaluate(kg, impact(kg, old, v))
        assert verify_against_full(kg)["consistent"]
        assert next(c for c in kg.conclusions(job) if c["subject"] == "DECISION")["status"] == verdict


@pytest.mark.parametrize("industry,applies", [
    ("危化品生产企业", False), ("危险化学品经营（带储存）企业", False),
    ("带储存的危化品经营企业", False), ("危化品经营(不带储存)", True),
    ("危险化学品经营（无储存）企业", True), ("化工企业", False), ("医药企业", False),
    ("船舶有限空间作业", False), ("船舶制造企业", True),
])
def test_industry_scope_at_both_entries(kg, industry, applies):
    # 认定入口只索引法律规章，用一份同范围的规章检验其过滤路径。
    doc = kg.get_node("DOC.GB46768-2025")
    doc.props["kind"] = "规章"
    kg.upsert_node(doc, kg.current_version())
    job = load_job(kg, mutate=lambda f: f["job"].update(industry=industry))
    assert bool(check_job(kg, job)["documents"]) == applies
    out = Service(kg).violation_determine("未设监护人", "2026-06-03", industry)
    assert bool(out["当时有效且适用的文件"]) == applies


def test_missing_industry_disclosed_in_drafts(full):
    svc = Service(full)
    job = load_job(full, mutate=lambda f: f["job"].pop("industry"))
    for text in (svc.job_check_plain(job)["答复草稿"],
                 svc.violation_determine_plain("未设监护人", "2026-06-03")["答复草稿"]):
        assert "未提供行业，按适用处理" in text and "带储存" in text


@pytest.mark.parametrize("plain", [False, True])
def test_missing_act_date_filters_today(full, plain):
    svc = Service(full)
    call = svc.violation_determine_plain if plain else svc.violation_determine
    day = date.today().isoformat()
    out = call("未设监护人")
    expected = call("未设监护人", day)
    assert out["行为日期"] == day
    assert out["当时有效且适用的文件"] == expected["当时有效且适用的文件"]
    assert out["认定"] == expected["认定"]
    assert f"未提供行为日期，按 {day} 当天有效的规定" in out["答复草稿" if plain else "说明"]


@pytest.mark.parametrize("source,day,warning", [
    ("2015年", "2015-07-01", True), ("2015", "2015-07-01", True),
    ("2015年7月", "2015-07-01", False), ("2015年7月15日", "2015-07-15", False),
])
def test_partial_date_warns_only_across_boundary(full, source, day, warning):
    svc = Service(full)
    out = svc.violation_determine_plain("未设监护人", source, "轻工")
    assert out["行为日期"] == day
    assert ("2015年7月1日前后规定不同" in out["答复草稿"]) == warning


def test_partial_month_detects_end_of_old_document_from_facts(full):
    doc = full.get_node("DOC.SAWS59-2015")
    doc.valid_to = "2024-01-15"
    full.upsert_node(doc, full.current_version())
    svc = Service(full)
    out = svc.violation_determine("2024年1月未设监护人", industry="轻工")
    assert out["行为日期"] == "2024-01-01" and "2024年1月15日前后规定不同" in out["说明"]
    excluded = svc.violation_determine("2024年1月未设监护人", industry="化工")
    assert "1月15日前后规定不同" not in excluded["说明"]


def test_candidate_edge_cannot_supply_alignment(full):
    src, dst = "历史测试#A1", "MEM13-2023#A5"
    for status, expected in [("candidate", None), ("confirmed", (dst, 1.0)), ("rejected", None)]:
        full.upsert_edge(Edge(src, "corresponds_to", dst, status=status), full.new_version("测试", status))
        assert ViolationEngine(full).align(src, ["MEM13-2023"]) == expected


def test_e3_clean_fixture_has_coverage(monkeypatch):
    from eval import e3_check

    monkeypatch.setattr(e3_check, "sample_cases", lambda n: [{"id": "无缺陷", "defects": []}])
    row, = e3_check.run(1)["rows"]
    assert row["decision"] == row["expected_decision"] == "可作业"


def test_no_material_judgment_from_onsite_veto_or_open_major_items():
    onsite = {"severity": "blocking", "status": "needs_onsite"}
    major = {"severity": "major", "status": "satisfied"}
    assert decide([onsite, major]) == "无法判断"
    assert decide([major | {"status": "missing_evidence"}]) == "无法判断"
    assert decide([onsite, {"severity": "blocking", "status": "satisfied"}]) == "可作业"


def test_viewer_flags_legacy_empty_permission(kg):
    job = load_job(kg)
    kg.put_conclusion("旧结论", job, "DECISION", "可作业", {"counts": {}}, [], kg.current_version())
    q = Queries(Service(kg))
    assert q.jobs()[0]["结论"] == q.report(job)["结论"] == "无法判断"
    assert "重新核查" in q.report(job)["结论说明"]
    assert kg.conclusions(job)[0]["status"] == "可作业"


@pytest.mark.parametrize("industry,applies", [
    ("危化品生产单位", False), ("危化品经营（不带有储存设施）", True),
    ("危险化学品经营（不含有储存设施）", True),
])
def test_storage_aliases_and_explicit_negative(kg, industry, applies):
    job = load_job(kg, mutate=lambda f: f["job"].update(industry=industry))
    assert bool(check_job(kg, job)["documents"]) == applies


def test_out_of_scope_job_spared_by_unrelated_obligation_edit(kg):
    job = load_job(kg, mutate=lambda f: f["job"].update(date="2020-01-01"))
    check_job(kg, job)
    old = kg.current_version()
    ob = kg.get_node("OB.GB46768-2025.5.9.1.c")
    ob.props["severity"] = "major"
    kg.upsert_node(ob, kg.new_version("测试", "调整不适用义务的等级"))
    imp = impact(kg, old, kg.current_version())
    reevaluate(kg, imp)
    assert len(kg.conclusions(job, current_only=False)) == 1
    assert verify_against_full(kg)["consistent"]


def test_penalty_basis_respects_document_scope(full):
    from shenru.store import Node

    clause = "WSL-2021#A45"
    penalty = "MEM13-2023#A19.P1.I1"
    case = "PC.范围测试"
    facts = "从业人员未佩戴劳动防护用品"
    version = full.new_version("测试", "案例在工贸行业引用的罚则")
    full.upsert_node(Node(case, "PenaltyCase", "测试案例", {"facts": facts}), version)
    full.upsert_edge(Edge(case, "violates", clause), version)
    full.upsert_edge(Edge(case, "cites_basis", penalty), version)
    svc = Service(full)
    for industry, expected in [("轻工", [penalty]), ("化工", [])]:
        out = svc.violation_determine(facts, "2026-06-03", industry)
        row = next(r for r in out["认定"] if r["违反的条款"]["锚点"] == clause)
        assert [p["锚点"] for p in row["罚则"]] == expected


def test_partial_month_spans_amendment_of_applicable_law(full):
    svc = Service(full)
    out = svc.violation_determine_plain("未设监护人", "2026年11月", "轻工")
    assert out["行为日期"] == "2026-11-01"
    assert "2026年11月6日前后规定不同" in out["答复草稿"] and "安全生产法" in out["答复草稿"]
