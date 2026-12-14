from conftest import load_job

from shenru.evolve.impact import apply_change_set, impact, new_change_set, reevaluate, verify_against_full
from shenru.reason.check import check_job

H2S = "TH.GB46768-2025.gas_alarm_ppm.硫化氢"
P = "OB.GB46768-2025."


def two_jobs(kg):
    load_job(kg, job_id="J1")

    def near_limit(f):
        f["gas"]["recheck"][2]["H2S"] = 6
        f["job"]["activity"] = ["设备检修"]
        f["job"]["gas_risk_during"] = False     # 风险评估认定作业中浓度保持稳定
        f["ppe"]["items"] = ["安全帽", "逃生呼吸器"]
    load_job(kg, job_id="J2", mutate=near_limit)
    for j in ("J1", "J2"):
        assert check_job(kg, j)["decision"] == "可作业"
    return kg.current_version()


def node_dict(n, **over):
    d = {"node_id": n.node_id, "type": n.type, "label": n.label, "props": dict(n.props), "valid_from": n.valid_from,
         "valid_to": n.valid_to, "status": n.status, "origin": n.origin, "confidence": n.confidence}
    d.update(over)
    return d


def test_threshold_revision_recomputes_only_dependents_and_matches_full(kg):
    v0 = two_jobs(kg)
    th = kg.get_node(H2S)
    cs = new_change_set(kg, "假设的标准修改单", "硫化氢报警值由 7 ppm 调整为 5 ppm",
                        [{"op": "upsert_node", "node": node_dict(th, props=th.props | {"value": 5})}])
    v1 = apply_change_set(kg, cs, "tester")
    imp = impact(kg, v0, v1)
    touched = {a["obligation"].removeprefix(P) for a in imp["affected"]}
    assert touched == {"4.5.2.c.3", "5.9.1.c", "5.9.1.verdict", "5.9.2", "5.11.2", "6.2.4.mechanical", "6.2.5"}
    assert len(imp["affected"]) == 14 and imp["total_conclusions"] > 150      # 两个作业各 7 条，其余一百多条不动
    rep = reevaluate(kg, imp)
    changed = {(c["job_id"], c["subject"].removeprefix(P)): (c["before"], c["after"]) for c in rep["changes"]}
    assert changed[("J2", "5.9.1.c")] == ("satisfied", "conflict")
    assert changed[("J2", "DECISION")] == ("可作业", "不得作业")
    assert ("J1", "5.9.1.c") not in changed and ("J1", "DECISION") not in changed
    assert verify_against_full(kg)["consistent"]


def test_unrelated_knowledge_touches_nothing(kg):
    v0 = two_jobs(kg)
    cs = new_change_set(kg, "新事故报告", "登记一起与现有义务无关的事故",
                        [{"op": "upsert_node", "node": {"node_id": "INC.X", "type": "Incident", "label": "某地窖事故",
                                                        "status": "confirmed"}}])
    imp = impact(kg, v0, apply_change_set(kg, cs, "tester"))
    assert imp["affected"] == [] and verify_against_full(kg)["consistent"]


def test_new_obligation_only_hits_jobs_it_applies_to(kg):
    v0 = two_jobs(kg)
    ob = {"node_id": P + "X.sludge", "type": "Obligation", "label": "清淤作业应安排专人在池外持续监测硫化氢",
          "props": {"doc": "GB46768-2025", "clause": "6.2.3", "subject": "作业单位", "modality": "MUST", "phase": "作业中",
                    "element": "气体检测", "summary": "清淤作业应安排专人在池外持续监测硫化氢",
                    "applies_when": "contains(job.activity, '清淤')", "check": "monitor.dedicated == True",
                    "claim": None, "verify": "document", "severity": "blocking", "kind": None},
          "valid_from": "2026-05-01", "status": "confirmed", "origin": "human"}
    cs = new_change_set(kg, "事故教训", "由清淤事故教训新增一条企业核查项", [{"op": "upsert_node", "node": ob}])
    imp = impact(kg, v0, apply_change_set(kg, cs, "tester"))
    assert [(a["job_id"], a["obligation"]) for a in imp["affected"]] == [("J1", P + "X.sludge")]
    rep = reevaluate(kg, imp)
    assert {(c["job_id"], c["subject"]): c["after"] for c in rep["changes"]} == {
        ("J1", P + "X.sludge"): "missing_evidence", ("J1", "DECISION"): "需补证",
        ("J2", P + "X.sludge"): "not_applicable"}
    assert verify_against_full(kg)["consistent"]


def test_validity_only_change_spares_jobs_still_inside_window(kg):
    v0 = two_jobs(kg)
    cs = new_change_set(kg, "标准换版预告", "5.2.1 将于 2027-07-01 被新版替代",
                        [{"op": "set_validity", "node_id": P + "5.2.1", "valid_to": "2027-07-01"}])
    imp = impact(kg, v0, apply_change_set(kg, cs, "tester"))
    assert imp["affected"] == [] and {s["job_id"] for s in imp["spared"]} == {"J1", "J2"}
    assert verify_against_full(kg)["consistent"]


def test_repealed_obligation_retires_conclusions(kg):
    v0 = two_jobs(kg)

    def bad(f):
        f["site"]["warning_sign"] = False
    load_job(kg, job_id="J3", mutate=bad)
    check_job(kg, "J3")
    cs = new_change_set(kg, "假设的修改单", "删除 4.2.1", [{"op": "remove_node", "node_id": P + "4.2.1"}])
    imp = impact(kg, v0, apply_change_set(kg, cs, "tester"))
    assert {a["obligation"] for a in imp["affected"]} == {P + "4.2.1"} and len(imp["affected"]) == 3
    reevaluate(kg, imp)
    assert all(c["subject"] != P + "4.2.1" for c in kg.conclusions("J3"))
    assert verify_against_full(kg)["consistent"]
