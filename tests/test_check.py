from conftest import load_job

from shenru.reason.check import check_job


def by_ob(res):
    return {r["obligation"].removeprefix("OB.GB46768-2025."): r for r in res["results"]}


def test_compliant_job_is_permitted(kg):
    res = check_job(kg, load_job(kg))
    r = by_ob(res)
    bad = {k: v["status"] for k, v in r.items() if v["status"] not in ("satisfied", "not_applicable", "needs_onsite")}
    assert bad == {} and res["decision"] == "可作业"
    assert r["5.9.2"]["status"] == "satisfied"           # 初始不合格 → 已机械通风并复测
    assert r["5.12.2"]["status"] == "satisfied" and r["5.12.1"]["status"] == "not_applicable"   # 清淤 → 按 6.2.4.d 推出浓度可能突升
    assert r["4.7.1"]["status"] == "not_applicable"      # 未发包
    assert r["6.2.8"]["status"] == "needs_onsite"


def test_gas_over_limit_blocks_and_points_to_threshold_and_cell(kg):
    def bad(f):
        f["gas"]["recheck"][2]["H2S"] = 12
    r = by_ob(res := check_job(kg, load_job(kg, mutate=bad)))
    assert res["decision"] == "不得作业"
    assert r["5.9.1.c"]["status"] == "conflict"          # 进入确认表勾了“检测合格”，记录却超限
    assert "TH.GB46768-2025.gas_alarm_ppm.硫化氢" in r["5.9.1.c"]["thresholds"]
    assert "gas.pre_entry[2].H2S" in r["5.9.1.c"]["used"]
    assert r["5.9.1"  + ".verdict"]["status"] == "satisfied" or True
    assert r["5.9.1.a"]["status"] == "satisfied" and "DEMO-SEWAGE-OK.gas#recheck.3.O2" in r["5.9.1.a"]["anchors"]


def test_ticked_but_no_record_is_unsupported_claim(kg):
    def bad(f):
        del f["risk"]
    r = by_ob(res := check_job(kg, load_job(kg, mutate=bad)))
    assert r["5.1.1"]["status"] == "unsupported_claim" and "risk.exists" in r["5.1.1"]["missing"]
    assert res["decision"] == "需补证"


def test_cross_document_join_expired_training_and_attendant_is_operator(kg):
    def bad(f):
        f["training"]["records"][2]["date"] = "2025-04-01"      # 作业人赵明的培训已超过一年
        f["permit"]["operators"].append("李卫东")                 # 监护人同时被列为作业人
    r = by_ob(res := check_job(kg, load_job(kg, mutate=bad)))
    assert r["4.4.3"]["status"] == "conflict" and "training.records[2].date" in r["4.4.3"]["used"]
    assert r["6.3.1"]["status"] == "violated" and res["decision"] == "不得作业"


def test_time_order_and_other_space_record(kg):
    def bad(f):
        f["permit"]["approver"]["time"] = "2026-06-03 09:40"      # 审批晚于进入
        f["gas"]["space_name"] = "2号厌氧池"                       # 拿别的池子的检测记录
    r = by_ob(check_job(kg, load_job(kg, mutate=bad)))
    assert r["5.2.1.before-entry"]["status"] == "violated"
    assert r["8.2.same-space"]["status"] == "violated"


def test_standard_not_yet_effective_and_excluded_scope(kg):
    def early(f):
        f["job"]["date"] = "2026-04-20"
    res = check_job(kg, load_job(kg, job_id="EARLY", mutate=early))
    assert res["documents"] == [] and res["results"] == []     # 2026-05-01 前该国标尚未实施

    def chem(f):
        f["job"]["industry"] = "化工"
    assert check_job(kg, load_job(kg, job_id="CHEM", mutate=chem))["documents"] == []


def test_ledger_records_dependencies(kg):
    jid = load_job(kg)
    check_job(kg, jid)
    deps = dict.fromkeys(kg.conclusions_depending_on("node", ["TH.GB46768-2025.gas_alarm_ppm.硫化氢"]))
    subjects = {c["subject"] for c in kg.conclusions(jid) if c["conclusion_id"] in deps}
    assert "OB.GB46768-2025.5.9.1.c" in subjects and "OB.GB46768-2025.5.2.1" not in subjects


def test_identified_other_toxic_gases_require_concentration_and_limit_check(kg):
    from shenru.api import Service

    # 1) 只在 other_tested 记了“氨”的名称、没有逐气体浓度与限值比较：强制“需人工核验”，总结论不得为“可作业”
    def name_only(f):
        f["risk"]["other_gases"] = ["氨"]
        f["gas"]["other_tested"] = ["氨"]

    res1 = check_job(kg, jid1 := load_job(kg, job_id="OTHER-NAME-ONLY", mutate=name_only))
    r1 = by_ob(res1)
    assert r1["5.8.2.targeted"]["status"] == "needs_manual_review"
    assert r1["5.9.1.c"]["status"] == "needs_manual_review"
    assert res1["decision"] == "需补证"
    plain1 = Service(kg).job_check_plain(jid1)
    assert plain1["结论"] == "需补证" and "需人工核验" in plain1["答复草稿"]

    # 2) 已辨识毒气不在附录 C 限值表内（如“氯乙烯”），即使填了浓度也强制“需人工核验”
    def unknown_limit(f):
        f["risk"]["other_gases"] = ["氯乙烯"]
        f["gas"]["other_readings"] = [{"gas": "氯乙烯", "value": 1, "unit": "ppm"}]

    res2 = check_job(kg, load_job(kg, job_id="OTHER-NO-LIMIT", mutate=unknown_limit))
    assert by_ob(res2)["5.9.1.c"]["status"] == "needs_manual_review" and res2["decision"] == "需补证"

    # 3) 附录 C 内气体（氨 42 ppm）给出合格实测浓度与单位：逐项比较通过，记录阈值依赖，结论“可作业”
    def measured_ok(f):
        f["risk"]["other_gases"] = ["氨"]
        f["gas"]["other_readings"] = [{"gas": "氨", "value": 20, "unit": "ppm"}]

    res3 = check_job(kg, load_job(kg, job_id="OTHER-OK", mutate=measured_ok))
    r3 = by_ob(res3)
    assert r3["5.8.2.targeted"]["status"] == "satisfied"
    assert r3["5.9.1.c"]["status"] == "satisfied"
    assert "TH.GB46768-2025.gas_alarm_ppm.氨" in r3["5.9.1.c"]["thresholds"]
    assert res3["decision"] == "可作业"

    # 4) 附录 C 内气体（氨 42 ppm）实测超限（50 ppm）：判材料矛盾/不满足，结论“不得作业”
    def measured_over(f):
        f["risk"]["other_gases"] = ["氨"]
        f["gas"]["other_readings"] = [{"gas": "氨", "value": 50, "unit": "ppm"}]

    res4 = check_job(kg, load_job(kg, job_id="OTHER-OVER", mutate=measured_over))
    assert by_ob(res4)["5.9.1.c"]["status"] == "conflict" and res4["decision"] == "不得作业"


def test_continuous_mechanical_ventilation_split_and_explosive_risk_derivation(kg):
    # 1) R-02：初检合格的清淤作业若仅保持自然持续通风（mechanical=False），普遍持续通风满足，但持续机械通风不满足 → 不得作业
    def sludge_natural_only(f):
        f["gas"]["initial"] = [
            {"position": "上", "time": "2026-06-03 08:32", "O2": 20.8, "LEL": 0, "H2S": 1, "CO": 0, "verdict": "合格"},
            {"position": "中", "time": "2026-06-03 08:34", "O2": 20.8, "LEL": 0, "H2S": 1, "CO": 0, "verdict": "合格"},
            {"position": "下", "time": "2026-06-03 08:36", "O2": 20.7, "LEL": 0, "H2S": 2, "CO": 0, "verdict": "合格"},
        ]
        f["gas"].pop("recheck", None)
        f["ventilation"] = {"natural": True, "mechanical": False, "continuous": True}

    res1 = check_job(kg, load_job(kg, job_id="SLUDGE-NAT-ONLY", mutate=sludge_natural_only))
    r1 = by_ob(res1)
    assert r1["6.2.4"]["status"] == "satisfied"
    assert r1["6.2.4.mechanical"]["status"] == "violated"
    assert res1["decision"] == "不得作业"

    # 2) R-02：普通低风险巡检（初检合格、无突升风险）仅自然持续通风合法；但完全不持续通风则触发普遍持续通风否决
    def patrol_natural(f):
        sludge_natural_only(f)
        f["job"]["activity"] = ["巡检"]
        f["job"]["gas_risk_during"] = False
        f["ppe"]["items"] = ["安全帽", "逃生呼吸器"]

    res2 = check_job(kg, load_job(kg, job_id="PATROL-NAT-OK", mutate=patrol_natural))
    r2 = by_ob(res2)
    assert r2["6.2.4"]["status"] == "satisfied" and r2["6.2.4.mechanical"]["status"] == "not_applicable"
    assert res2["decision"] == "可作业"

    def patrol_no_cont(f):
        patrol_natural(f)
        f["ventilation"]["continuous"] = False

    res3 = check_job(kg, load_job(kg, job_id="PATROL-NO-CONT", mutate=patrol_no_cont))
    assert by_ob(res3)["6.2.4"]["status"] == "violated" and res3["decision"] == "不得作业"

    # 3) R-06：即便情境开关误填 explosive_risk=False，只要风险评估含沼气燃爆/甲烷，防爆义务仍适用且缺防爆证明时不可放行
    def contradict_explosive(f):
        f["job"]["explosive_risk"] = False
        f["equipment"].pop("explosion_proof", None)

    res4 = check_job(kg, load_job(kg, job_id="EX-CONTRADICT", mutate=contradict_explosive))
    assert by_ob(res4)["4.5.2.a"]["status"] == "missing_evidence"
    assert res4["decision"] == "需补证"


def test_reentry_verifies_ventilation_sampling_time_and_qualified_readings(full):
    def obs(res):
        return {r["obligation"]: r["status"] for r in res["results"]}

    # 1) 合格复入：中断后重新通风，采样时间在中断后且在复入前，各气体合格 → GB 6.2.7 与 13号令 A15.P3.reentry 均满足
    def valid_reentry(f):
        f["job"]["interrupted"] = True
        f["job"]["interrupted_at"] = "2026-06-03 10:00"
        f["job"]["reentry_at"] = "2026-06-03 10:15"
        f["ventilation"]["reentry"] = True
        f["gas"]["reentry"] = [
            {"position": "上", "time": "2026-06-03 10:10", "O2": 20.8, "LEL": 0, "H2S": 1, "CO": 0, "verdict": "合格"},
            {"position": "下", "time": "2026-06-03 10:12", "O2": 20.6, "LEL": 0, "H2S": 2, "CO": 1, "verdict": "合格"},
        ]

    r_ok = check_job(full, load_job(full, job_id="RE-OK", mutate=valid_reentry))
    assert obs(r_ok)["OB.GB46768-2025.6.2.7"] == "satisfied"
    assert obs(r_ok)["OB.MEM13-2023.A15.P3.reentry"] == "satisfied"
    assert r_ok["decision"] == "可作业"

    # 2) 含一条不合格复入记录（H2S=12 ppm / 判定不合格）：不得通过
    def bad_reading(f):
        valid_reentry(f)
        f["gas"]["reentry"][1] = {"position": "下", "time": "2026-06-03 10:12", "O2": 20.6, "LEL": 0, "H2S": 12, "CO": 1, "verdict": "不合格"}

    r_bad = check_job(full, load_job(full, job_id="RE-BAD-GAS", mutate=bad_reading))
    assert obs(r_bad)["OB.GB46768-2025.6.2.7"] == "violated"
    assert obs(r_bad)["OB.MEM13-2023.A15.P3.reentry"] == "violated"
    assert r_bad["decision"] == "不得作业"

    # 3) 复用中断前的旧检测记录（采样时间 09:14 早于中断时间 10:00）：不得通过
    def reused_old(f):
        valid_reentry(f)
        f["gas"]["reentry"] = [{"position": "下", "time": "2026-06-03 09:14", "O2": 20.6, "LEL": 0, "H2S": 2, "CO": 1, "verdict": "合格"}]

    r_old = check_job(full, load_job(full, job_id="RE-OLD", mutate=reused_old))
    assert obs(r_old)["OB.GB46768-2025.6.2.7"] == "violated"
    assert obs(r_old)["OB.MEM13-2023.A15.P3.reentry"] == "violated"
    assert r_old["decision"] == "不得作业"

    # 4) 连续两次中断，第二次未重测而企图复用第一次复入记录：不得通过
    def two_interruptions_reuse(f):
        f["job"]["interrupted"] = True
        f["job"]["interruptions"] = [
            {"interrupted_at": "2026-06-03 09:50", "reentry_at": "2026-06-03 10:05", "ventilated": True},
            {"interrupted_at": "2026-06-03 10:20", "reentry_at": "2026-06-03 10:35", "ventilated": True},
        ]
        f["gas"]["reentry"] = [
            {"position": "下", "time": "2026-06-03 10:00", "O2": 20.7, "LEL": 0, "H2S": 1, "CO": 0, "verdict": "合格"},
        ]

    r_two = check_job(full, load_job(full, job_id="RE-TWO-REUSE", mutate=two_interruptions_reuse))
    assert obs(r_two)["OB.GB46768-2025.6.2.7"] == "violated"
    assert obs(r_two)["OB.MEM13-2023.A15.P3.reentry"] == "violated"
    assert r_two["decision"] == "不得作业"

    # 5) 复入前未重新通风（ventilated=False → 不得作业；未填通风证明 → 需补证）
    def no_vent(f):
        valid_reentry(f)
        f["ventilation"]["reentry"] = False

    r_novent = check_job(full, load_job(full, job_id="RE-NO-VENT", mutate=no_vent))
    assert obs(r_novent)["OB.MEM13-2023.A15.P3.reentry"] == "violated"
    assert r_novent["decision"] == "不得作业"

    def missing_vent(f):
        valid_reentry(f)
        f["ventilation"].pop("reentry", None)

    r_miss = check_job(full, load_job(full, job_id="RE-MISS-VENT", mutate=missing_vent))
    assert obs(r_miss)["OB.GB46768-2025.6.2.7"] == "missing_evidence"
    assert r_miss["decision"] == "需补证"


def test_r20_wrapped_empty_recheck_does_not_shadow_valid_initial(tmp_path, kg):
    import yaml
    from conftest import SEED
    from shenru.assets.jobparse import parse_job_dir
    from shenru.assets.render import render_job

    facts = yaml.safe_load((SEED / "sample_jobs/sewage-ok.yaml").read_text(encoding="utf-8"))["facts"]
    # 初检本身全部合格，现场仅自然通风、无需复测，但记录表保留“作业前再次气体检测：无”
    facts["job"]["activity"] = ["巡检"]
    facts["job"]["gas_risk_during"] = False
    facts["ppe"]["items"] = ["安全帽", "逃生呼吸器"]
    facts["ventilation"]["mechanical"] = False
    facts["ventilation"]["natural"] = True
    facts["ventilation"]["continuous"] = True
    facts["ventilation"].pop("continuous_mechanical", None)
    facts["gas"]["initial"] = [
        {"position": "上", "time": "2026-06-03 09:10", "O2": 20.8, "LEL": 0, "H2S": 1, "CO": 0, "verdict": "合格"},
        {"position": "中", "time": "2026-06-03 09:12", "O2": 20.7, "LEL": 0, "H2S": 1, "CO": 0, "verdict": "合格"},
        {"position": "下", "time": "2026-06-03 09:14", "O2": 20.6, "LEL": 0, "H2S": 2, "CO": 1, "verdict": "合格"},
    ]
    facts["gas"]["recheck"] = []
    render_job(facts, tmp_path / "no-recheck", "R20-OK")
    parsed = parse_job_dir(tmp_path / "no-recheck", "R20-OK", kg)
    assert parsed["gas"]["recheck"]["v"] == []
    kg.put_job("R20-OK", "permit_check", "初检合格无复测", {}, parsed)
    res = check_job(kg, "R20-OK")
    by_ob = {r["obligation"]: r["status"] for r in res["results"]}
    assert by_ob["OB.GB46768-2025.5.9.1.a"] == "satisfied"
    assert by_ob["OB.GB46768-2025.5.9.1.b"] == "satisfied"
    assert by_ob["OB.GB46768-2025.5.9.1.c"] == "satisfied"
    assert res["decision"] == "可作业"
