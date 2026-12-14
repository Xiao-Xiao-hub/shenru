import json

from conftest import load_job

from shenru.api import Service


def test_search_respects_date_and_ranks_relevant_obligation(kg):
    api = Service(kg)
    top = api.kg_search("硫化氢浓度超过多少不能进入", date="2026-06-03")["结果"]
    assert any(r["编号"] == "OB.GB46768-2025.5.9.1.c" for r in top[:3])
    assert api.kg_search("硫化氢浓度超过多少不能进入", date="2026-04-01")["结果"] == []      # 标准尚未实施
    th = api.kg_search("一氧化碳 报警值", types=["Threshold"])["结果"][0]
    assert th["项"] == "一氧化碳" and th["值"] in (25, 30)


def test_cite_and_node_have_provenance(kg):
    api = Service(kg)
    c = api.cite("GB46768-2025#6.3.1")
    assert c["原文"].startswith("监护人应佩戴明显标识") and c["生效日期"] == "2026-05-01"
    n = api.kg_node("OB.GB46768-2025.6.3.1")
    assert n["出处"][0]["锚点"] == "GB46768-2025#6.3.1"
    assert {"关系": "about", "方向": "→", "节点": "CE.安全监护", "名称": "安全监护"} in n["相邻"]


def test_multi_hop_path_between_obligations_via_control_element(kg):
    p = Service(kg).kg_path("OB.GB46768-2025.5.8.2", "OB.GB46768-2025.6.2.3")
    assert p["跳数"] == 2 and p["路径"][0]["到"] == "CE.气体检测"


def test_job_check_report_and_explain(kg):
    api = Service(kg, viewer_base="http://127.0.0.1:8900")

    def bad(f):
        f["gas"]["recheck"][2]["H2S"] = 12
        del f["briefing"]
    jid = load_job(kg, mutate=bad)
    rep = api.job_check(jid)
    assert rep["结论"] == "不得作业" and rep["查看链接"].endswith(jid)
    first = rep["明细"][0]
    assert first["等级"] == "否决项" and first["条款"]["原文"]
    h2s = next(f for f in rep["明细"] if f["义务"].endswith("5.9.1.c"))
    assert h2s["结果"] == "材料矛盾" and h2s["核对到的事实"]["gas.pre_entry[2].H2S"] == 12
    assert {"编号": "TH.GB46768-2025.gas_alarm_ppm.硫化氢", "值": 7} in h2s["用到的阈值"]
    br = next(f for f in rep["明细"] if f["义务"].endswith(".5.3"))
    assert br["结果"] == "声明无佐证" and "briefing.exists" in br["缺少的材料或字段"]
    ex = api.explain(jid, "OB.GB46768-2025.5.9.1.c")
    assert {"类别": "图谱节点", "对象": "TH.GB46768-2025.gas_alarm_ppm.硫化氢"} in ex["依赖"]
    links = {link["编号"]: link for link in ex["义务引用"]}
    for target, field in [("RT.气体检测记录表", "check: gas.pre_entry"), ("RT.进入确认表", "claim: entry.confirm.gas_ok"),
                          ("TH.GB46768-2025.gas_alarm_ppm.硫化氢", "check: gas_alarm_ppm.硫化氢")]:
        assert field in links[target]["字段依据"]
        assert "GB46768-2025#5.9.1.c" in links[target]["出处"]
        assert api.kg_path(ex["义务"], target)["跳数"] == 1
    assert "GB46768-2025#附录C" in links["TH.GB46768-2025.gas_alarm_ppm.硫化氢"]["出处"]
    assert [e.dst for e in kg.edges(src="OB.GB46768-2025.4.2.2", rel="requires_record")] == ["RT.现场勘察或照片"]
    assert not kg.edges(src="OB.GB46768-2025.4.5.2.b", rel="requires_record")
    assert not kg.edges(src="OB.GB46768-2025.5.9.1.a", rel="has_threshold")  # 内联氧含量常数
    json.dumps(rep, ensure_ascii=False)     # 必须能直接序列化


def test_feedback_then_confirm_updates_only_what_depends(kg):
    api = Service(kg)
    jid = load_job(kg)
    assert api.job_check(jid)["结论"] == "可作业"
    # 企业反馈只能调整企业报警设定值（enterprise_value），法定准入底线（value=7）不变，只影响设备报警设置项 4.5.2.c.3
    fb = api.feedback_submit("TH.GB46768-2025.gas_alarm_ppm.硫化氢", {"props": {"value": 1}}, by="安全员", note="演示：收紧硫化氢限值")
    assert api.pending_changes()["待确认"][0]["change_set_id"] == fb["变更集"]
    assert api.job_check(jid)["结论"] == "可作业"            # 未确认的反馈不影响结论
    pv = api.update_preview(fb["变更集"])                   # 预览：看得到影响，绑定图谱版本，不改数据
    assert pv["基准图谱版本"] == 1
    assert {"作业": jid, "对象": "OB.GB46768-2025.4.5.2.c.3", "之前": "满足", "之后": "不满足"} in pv["结论将变化"]
    assert not any(c["对象"] == "DECISION" for c in pv["结论将变化"])
    assert kg.current_version() == 1 and api.job_check(jid)["结论"] == "可作业"
    res = api.update_apply(fb["变更集"], reviewer="安全主管")
    assert res["图谱版本"] == "1 → 2" and res["不受影响"]["重算条数"] == 1
    assert {"作业": jid, "对象": "OB.GB46768-2025.4.5.2.c.3", "之前": "满足", "之后": "不满足"} in res["结论变化"]
    assert kg.get_node("TH.GB46768-2025.gas_alarm_ppm.硫化氢").props["value"] == 7
    assert kg.get_node("TH.GB46768-2025.gas_alarm_ppm.硫化氢").props["enterprise_value"] == 1
    assert api.job_check(jid)["结论"] == "可作业"            # 法定准入线仍为 7 ppm，复测 H2S=2 ppm 仍可作业
    assert api.update_apply(fb["变更集"], reviewer="安全主管")["错误"]      # 不能重复应用
    assert api.update_reject(fb["变更集"], reviewer="安全主管")["错误"]     # 已生效的变更不能驳回


def test_search_ranks_norms_apart_from_cases_and_reports_versions_of_named_documents(full):
    svc = Service(full)
    r = svc.kg_search("检查的是2023年12月31日轻工企业有限空间作业。13号令都公布了，这一天能说59号令已经废止、直接换成13号令了吗？",
                      "2023-12-31")
    assert all(x["类型"] in ("Obligation", "Clause", "Threshold") for x in r["结果"])
    cards = {c["编号"]: c for c in r["涉及的文件"]}
    assert set(cards) == {"DOC.SAWS59-2013", "DOC.SAWS59-2015", "DOC.MEM13-2023"}      # “13号令”不会带出第 3 号令
    assert cards["DOC.SAWS59-2015"]["2023-12-31 是否有效"] == "有效"
    assert cards["DOC.MEM13-2023"]["2023-12-31 是否有效"] == "尚未施行" and cards["DOC.MEM13-2023"]["发布日期"] == "2023-11-29"
    assert cards["DOC.MEM13-2023"]["替代了"] == ["DOC.SAWS59-2015"] and "轻工" in cards["DOC.MEM13-2023"]["只适用于"]
    assert "涉及的文件" not in svc.kg_search("监护人能不能进入有限空间", "2026-06-01")


def test_catalogue_and_amendment_decision_are_in_the_graph_and_cite_links_old_and_new_text(full):
    svc = Service(full)
    assert "腌制池" in svc.cite("MEM-2023-37-catalogue#五.1")["原文"]
    assert "未列出的有限空间，企业也应当" in svc.cite("MEM-2023-37-catalogue#说明")["原文"]
    assert svc.cite("NPCSC-20261106-amendment#施行条款")["原文"].startswith("本决定自公布之日起施行")
    old = svc.cite("WSL-2021#A8.P1")                       # 2026-11-06 修改决定改了这一款
    assert old["失效日期"] == "2026-11-06" and old["状态"] == "本条已被修改"
    new = old["修改后的版本"]
    assert new["锚点"] == "WSL-2021#A8.P1@20261106" and "纳入国民经济和社会发展规划" in new["原文"]
    assert new["修改依据"] == "NPCSC-20261106-amendment#第二项"
    again = svc.cite(new["锚点"])                           # 新版本自己也能取原文，并指回旧版本
    assert again["生效日期"] == "2026-11-06" and again["修改前的版本"]["锚点"] == "WSL-2021#A8.P1"
    hits = [x["编号"] for x in svc.kg_search("酒厂的发酵池是不是重点监管目录里的有限空间", "2026-11-17")["结果"]]
    assert "MEM-2023-37-catalogue#五.1" in hits[:3]


def test_feedback_on_threshold_used_by_blocking_obligation_warns_about_decision_line(kg):
    """被否决项引用的阈值（硫化氢 ppm）登记建议时明确法定准入底线不变、仅收紧企业内部设定；没被否决项引用的阈值不加这句。"""
    api = Service(kg)
    used = api.feedback_submit("TH.GB46768-2025.gas_alarm_ppm.硫化氢", {"props": {"value": 5}}, by="测试")
    assert "法定准入底线" in used["答复草稿"] and "5.9.1.c" in used["答复草稿"] and "标准修订依据" in used["答复草稿"]
    other = next(n for n in kg.nodes(type="Threshold") if n.props.get("key") == "氨")
    unused = api.feedback_submit(other.node_id, {"props": {"value": 1}}, by="测试")
    assert "法定准入底线" not in unused["答复草稿"]


def test_enterprise_feedback_cannot_relax_statutory_threshold_and_preview_binds_version(kg):
    api = Service(kg)
    jid = load_job(kg)
    api.job_check(jid)

    # 1) 放宽法定底线（7 → 10 ppm）或停用法定阈值均被拒绝，不产生变更集
    looser = api.feedback_submit("TH.GB46768-2025.gas_alarm_ppm.硫化氢", {"props": {"value": 10}}, by="企业安全员")
    assert "错误" in looser and "不能放宽" in looser["错误"]
    disable = api.feedback_submit("TH.GB46768-2025.gas_alarm_ppm.硫化氢", {"status": "rejected"}, by="企业安全员")
    assert "错误" in disable
    assert api.pending_changes()["待确认"] == []

    # 2) 预览与确认绑定同一图谱版本：若预览后图谱因其他变更升版，旧版本确认被拦，须重做预览（不同节点可重预览后确认，同节点并发修订则拒绝覆盖）
    other_th = next(n for n in kg.nodes(type="Threshold") if n.props.get("key") == "氨" and n.props.get("table") == "gas_alarm_ppm")
    fb_a = api.feedback_submit("TH.GB46768-2025.gas_alarm_ppm.硫化氢", {"props": {"value": 5}}, by="甲")
    fb_b = api.feedback_submit(other_th.node_id, {"props": {"value": 20}}, by="乙")
    fb_conflict = api.feedback_submit("TH.GB46768-2025.gas_alarm_ppm.硫化氢", {"props": {"value": 4}}, by="丙")

    # 先应用 fb_a，图谱由 1 升至 2
    assert api.update_apply(fb_a["变更集"], reviewer="主管")["图谱版本"] == "1 → 2"

    # fb_b 的预览仍停在第 1 版，直接应用会被版本绑定拦截；重新预览绑定第 2 版后可正常应用
    stale = api.update_apply(fb_b["变更集"], reviewer="主管")
    assert "错误" in stale and "重新预览" in stale["错误"]
    pv_b2 = api.update_preview(fb_b["变更集"])
    assert pv_b2["基准图谱版本"] == 2
    assert api.update_apply(fb_b["变更集"], reviewer="主管", expected_version=2)["图谱版本"] == "2 → 3"

    # fb_conflict 与已应用的 fb_a 改的是同一节点，基础修订号已落后，不允许旧快照覆盖
    assert "错误" in api.update_preview(fb_conflict["变更集"])
    assert "错误" in api.update_apply(fb_conflict["变更集"], reviewer="主管")


def test_r24_explain_and_job_check_reuse_derived_fact_projection(kg):
    def derived_only(f):
        # 原始事实不显式给 gas_risk_during，由 GB 46768 文档的 derive 规则从“清淤”自动推出 True
        f["job"].pop("gas_risk_during", None)
        f["job"]["activity"] = ["清淤"]
        f["ventilation"]["mechanical"] = False
        f["ventilation"].pop("continuous_mechanical", None)

    jid = load_job(kg, job_id="R24-DERIVE", mutate=derived_only)
    api = Service(kg)
    jc = api.job_check(jid)
    ob_id = "OB.GB46768-2025.6.2.4.mechanical"
    row = next(x for x in jc["明细"] if x["义务"] == ob_id)
    assert row["结果"] == "不满足"
    assert row["核对到的事实"]["job.gas_risk_during"] is True
    exp = api.explain(jid, ob_id)
    assert exp["核对到的事实"]["job.gas_risk_during"] is True
