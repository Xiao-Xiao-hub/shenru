from conftest import load_job

from shenru.api import Service
from shenru.reason.check import check_job


def test_build_parses_all_registered_documents(full):
    arts = lambda doc: sum(1 for n in full.nodes("Clause") if n.node_id.startswith(doc + "#") and n.props["kind"] == "article")
    assert (arts("MEM13-2023"), arts("SAWS59-2015"), arts("SAWS59-2013"), arts("WSL-2021")) == (22, 31, 30, 119)
    assert (arts("WSL-2014"), arts("WSL-2009"), arts("PEN15-2015"), arts("EPM88-2019"), arts("EPM88-2016"), arts("TRN3-2015")) == (114, 97, 69, 49, 48, 34)
    assert full.get_node("MEM13-2023#A22.P1").props["text"].startswith("本规定自2024年1月1日起施行")
    assert full.get_node("MEM13-2023#A22.P2") is None                       # 正文后的 PDF 附件版不入库
    assert len(full.nodes("Obligation")) == 113
    assert [e.dst for e in full.edges(src="DOC.MEM13-2023", rel="supersedes")] == ["DOC.SAWS59-2015"]


def test_sample_job_checked_against_both_documents(full):
    res = check_job(full, load_job(full))
    assert {"GB46768-2025", "MEM13-2023", "WSL-2021"} <= set(res["documents"]) and res["decision"] == "可作业"
    bad = {r["obligation"]: r["status"] for r in res["results"] if r["status"] not in ("satisfied", "not_applicable", "needs_onsite")}
    assert bad == {}


def test_temporal_replay_same_materials_different_dates(full):
    """同一份材料放在不同日期：适用的文件不同，结论的依据也不同。"""
    def at(date, jid):
        def m(f):
            f["job"]["date"] = date
            f["gas"]["recheck"][2]["H2S"] = 9            # 9 ppm：超过国标 5.9.1 c) 的 7 ppm
        return check_job(full, load_job(full, job_id=jid, mutate=m))
    y2023, y2025, y2026 = at("2023-06-03", "T23"), at("2025-06-03", "T25"), at("2026-06-03", "T26")
    core = lambda r: [d for d in r["documents"] if d.split("-")[0] in ("GB46768", "MEM13", "SAWS59", "WSL")]
    assert core(y2023) == ["SAWS59-2015", "WSL-2021"]             # 13 号令和国标都还没实施
    assert core(y2025) == ["MEM13-2023", "WSL-2021"]              # 59 号令已废止，国标未实施
    assert core(y2026) == ["GB46768-2025", "MEM13-2023", "WSL-2021"]
    # 13 号令只要求“先通风、再检测、后作业”，没有给数值；国标实施后 9 ppm 才有明确的否决依据
    r25 = {r["obligation"]: r["status"] for r in y2025["results"]}
    r26 = {r["obligation"]: r["status"] for r in y2026["results"]}
    assert r25["OB.MEM13-2023.A14.P1"] == "satisfied" and "OB.GB46768-2025.5.9.1.c" not in r25
    assert r26["OB.GB46768-2025.5.9.1.c"] == "conflict" and y2026["decision"] == "不得作业"


def test_13_order_does_not_apply_outside_gongmao_but_gb_does(full):
    def m(f):
        f["job"]["industry"] = "市政"
    res = check_job(full, load_job(full, job_id="MUNI", mutate=m))
    assert "MEM13-2023" not in res["documents"] and {"GB46768-2025", "WSL-2021"} <= set(res["documents"])


def test_obligation_to_penalty_clause_is_a_graph_hop(full):
    api = Service(full)
    n = api.kg_node("OB.MEM13-2023.A11.P1")
    assert {"关系": "penalized_by", "方向": "→", "节点": "MEM13-2023#A19.P1.I1",
            "名称": "工贸企业有限空间作业安全规定 第十九条第一款第（一）项"} in n["相邻"]
    assert api.cite("MEM13-2023#A19.P1.I1")["原文"] == "未按照规定设置明显的有限空间安全警示标志的；"
