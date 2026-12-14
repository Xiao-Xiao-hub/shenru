"""依据包（regulation_lookup）与重复调用提醒。"""
import json

from shenru.api import Service
from shenru.mcp.server import FINISH_HINTS, RepeatGuard
from shenru.pack import parse_date

from conftest import load_job


def _anchors(pack: dict) -> set[str]:
    return {c["锚点"] for c in pack["规定"]}


def test_parse_date_accepts_common_chinese_and_iso_forms():
    assert parse_date("2022年5月检查时发现") == "2022-05-01"
    assert parse_date("2014年6月10日的档案") == "2014-06-10"
    assert parse_date("2022-03-10") == "2022-03-10"
    assert parse_date("2020年的事故") == "2020-07-01"
    assert parse_date("监护人能不能下去") is None


def test_lookup_returns_current_clause_text_validity_and_penalty_in_one_call(full):
    svc = Service(full)
    svc.today = "2026-11-17"
    p = svc.regulation_lookup("监护人能不能进入有限空间帮忙作业？")
    assert p["检索日期"].startswith("2026-11-17")
    assert {"GB46768-2025#6.3.1", "MEM13-2023#A15.P1"} <= _anchors(p)
    card = next(c for c in p["规定"] if c["锚点"] == "MEM13-2023#A15.P1")
    assert "不得离开作业现场" in card["原文"] and "现行有效" in card["有效期"] and card["等级"] == "否决项"
    assert card["出处"].startswith("《工贸企业有限空间作业安全规定》（应急管理部令第13号）第十五条")
    pens = [c["违反后的罚则"] for c in p["规定"] if isinstance(c.get("违反后的罚则"), dict) and "整条原文" in c["违反后的罚则"]]
    assert pens and "罚款" in pens[0]["整条原文"]          # 处罚幅度在整条开头，只取某一项会丢金额
    assert "下一步" in p and "直接作答" in p["下一步"]
    assert any("只适用于" in s for s in p["适用范围"])


def test_lookup_uses_the_date_written_in_the_question_and_keeps_later_rules_apart(full):
    svc = Service(full)
    svc.today = "2026-11-17"
    p = svc.regulation_lookup("2022年5月检查发现食品厂污水池入口没有设置有限空间安全警示标志，违反哪条，怎么罚？")
    assert p["检索日期"].startswith("2022-05-01") and "识别" in p["检索日期"]
    docs = {a.split("#")[0] for a in _anchors(p)}
    assert "SAWS59-2015" in docs and not docs & {"MEM13-2023", "GB46768-2025"}     # 当时 13 号令、国标都还没施行
    other = next(v for k, v in p.items() if "当天不适用" in k)
    assert all("尚未施行" in c["有效期"] or "已失效" in c["有效期"] for c in other)


def test_lookup_expands_to_other_obligations_of_the_same_control_element(full):
    svc = Service(full)
    svc.today = "2026-11-17"
    p = svc.regulation_lookup("监护人想进罐里搭把手，或去拿工具离开几分钟，行吗？他在外面该盯什么？")
    more = next(v for k, v in p.items() if k.startswith("同一管理环节"))
    assert any(r["环节"] == "安全监护" for r in more)
    assert not {r["锚点"] for r in more} & _anchors(p)


def test_lookup_pairs_both_units_of_a_gas_alarm_value(full):
    svc = Service(full)
    svc.today = "2026-11-17"
    p = svc.regulation_lookup("一氧化碳报警值质量浓度和ppm各是多少？")
    co = [t["数值"] for t in p["数值界限"] if t["项目"] == "一氧化碳"]
    assert len(co) == 1 and co[0].startswith("30 mg/m³，换算成体积比是 25 ppm")


def test_repeat_guard_puts_a_notice_first_and_does_not_duplicate_changes(kg):
    load_job(kg)
    svc = Service(kg)
    svc.finish_hint = FINISH_HINTS["nexent"]
    g = RepeatGuard(svc)
    first = json.loads(g.run("kg_search", {"q": "监护"}, lambda: svc.kg_search("监护")))
    again = json.loads(g.run("kg_search", {"q": "监护"}, lambda: svc.kg_search("监护")))
    assert "注意" not in first and list(again)[0] == "注意" and "<final_answer>" in again["注意"]
    assert again["结果"] == first["结果"]
    th = next(n for n in kg.nodes("Threshold") if n.props.get("key") == "硫化氢" and n.props.get("table") == "gas_alarm_ppm")
    args = {"t": th.node_id}
    r1 = json.loads(g.run("feedback_submit", args, lambda: svc.feedback_submit(th.node_id, {"props": {"value": 5}}, "用户"), replay=True))
    r2 = json.loads(g.run("feedback_submit", args, lambda: svc.feedback_submit(th.node_id, {"props": {"value": 5}}, "用户"), replay=True))
    assert r1["变更集"] == r2["变更集"] and len(svc.pending_changes()["待确认"]) == 1
    assert r1["改动"]["enterprise_value"] == {"现在": 7, "建议改为": 5} and "影响预览" in r1


def test_plain_job_report_reads_like_sentences_and_marks_the_reading_over_the_limit(kg):
    def bad(f):
        f["gas"]["recheck"][2]["H2S"] = 12
    jid = load_job(kg, mutate=bad)
    svc = Service(kg)
    raw = svc.job_check(jid)
    rep = svc.job_check_plain(jid)
    assert rep["结论"] == raw["结论"] == "不得作业"
    h2s = next(p for p in rep["否决项问题"] if p["锚点"] == "GB46768-2025#5.9.1.c")
    assert h2s["结果"].startswith("材料矛盾（") and h2s["条款"].endswith("5.9.1 c)")
    assert any("硫化氢（ppm） 12（超过限值 7 ppm）" in x for x in h2s["材料里看到的"])
    assert any(x.startswith("进入确认表 · 确认项：气体检测合格：是") for x in h2s["材料里看到的"])
    assert not any("gas." in x or "entry." in x for x in h2s["材料里看到的"])          # 不出现内部字段路径
    draft = rep["答复草稿"]
    assert draft.startswith("结论：不得作业。") and "环境判定｜材料矛盾" in draft and "超过限值 7 ppm" in draft
    assert draft.rstrip().endswith("仍由作业负责人和监护人负责。") and "下一步" in rep
    assert all(set(o) == {"环节", "要求", "锚点"} for o in rep.get("需现场确认", []))


def test_plain_violation_names_the_item_gives_one_penalty_and_a_draft(full):
    svc = Service(full)
    out = svc.violation_determine_plain("食品厂污水池口没有设置有限空间安全警示标志", "2022年5月", "轻工")
    assert out["行为日期"] == "2022-05-01"
    v = out["认定"][0]
    assert v["违反的条款"]["锚点"] == "SAWS59-2015#A19" and v["违反的条款"]["最相关的一项"]["锚点"] == "SAWS59-2015#A19.P1.I2"
    assert v["罚则"]["锚点"].startswith("SAWS59-2015#A28") and "5万元以下" in v["罚则"]["整条原文"]
    assert "第十九条" in out["答复草稿"] and "5万元以下的罚款" in out["答复草稿"] and "处罚决定由执法机关作出" in out["答复草稿"]
    assert "MEM13-2023" not in out["答复草稿"]          # 2022 年 5 月 13 号令还没施行


def test_rank_fuses_keyword_and_vector_order_and_keeps_keyword_scale(full):
    """向量索引是可选的：这里用一个假的相似度表，检验融合只改变义务和条款的名次，第一名的得分与关键词检索同一量级。"""
    svc = Service(full)
    q = "监护人能不能下去帮一把"
    plain = svc._rank(q, "2026-11-17", None)
    target = "GB46768-2025#6.3.4"            # 关键词检索排不到最前的一条

    class Fake:
        def similarities(self, query):
            return {n.node_id: (1.0 if n.node_id == target else 0.1) for t in ("Obligation", "Clause") for n in full.nodes(t)}

    svc.vectors = Fake()
    fused = svc._rank(q, "2026-11-17", None)
    pos = lambda rows: next(i for i, (_, n) in enumerate(rows) if n.node_id == target)
    assert pos(fused) < pos(plain) and pos(fused) < 5
    assert abs(fused[0][0] - plain[0][0]) < 1e-6
    assert {n.type for _, n in fused} >= {"Obligation", "Clause"}
    assert all(a >= b for (a, _), (b, _) in zip(fused, fused[1:]))


def test_job_id_with_letter_o_typed_as_zero_is_resolved_and_unknown_ids_list_candidates(kg):
    load_job(kg, job_id="DEMO-SEWAGE-OK")
    svc = Service(kg)
    rep = svc.job_check_plain("DEM0-SEWAGE-OK")
    assert rep["作业"] == "DEMO-SEWAGE-OK" and "DEM0-SEWAGE-OK" in rep["说明"] and rep["结论"] == "可作业"
    miss = svc.job_check_plain("J-不存在")
    assert "错误" in miss and miss["现有的相近编号"] == ["DEMO-SEWAGE-OK"] and "下一步" in miss


def test_feedback_returns_a_draft_that_counts_recomputed_and_changed_conclusions(kg):
    jid = load_job(kg)
    svc = Service(kg)
    svc.job_check(jid)
    th = next(n for n in kg.nodes("Threshold") if n.props.get("key") == "硫化氢" and n.props.get("table") == "gas_alarm_ppm")
    out = svc.feedback_submit(th.node_id, {"props": {"value": 0.5}}, "用户", "试验")
    d = out["答复草稿"]
    assert "硫化氢报警值（ppm） 现在是 7，建议改为 0.5" in d and "还没有生效" in d and "需要重算" in d
    assert "由“满足”变为“材料矛盾”" in d or "由“满足”变为“不满足”" in d       # 样例里中部检测点硫化氢 1 ppm，高于 0.5
    assert "不是法规限值的变更" in d and out["状态"] == "待确认"
    six = svc.feedback_submit(th.node_id, {"props": {"value": 6}}, "用户")["答复草稿"]
    assert "有毒有害气体报警值按 GBZ 2.1 的容许浓度设置" in six and "由“满足”变为“不满足”，共 1 次作业" in six and "4.5.2 c)" in six     # 报警仪设定值 7 与新限值 6 对不上
    same = svc.feedback_submit(th.node_id, {"props": {"value": 7}}, "用户")
    assert "没有实际改动" in same["答复草稿"] and "没有任何一条结论会改变" in same["答复草稿"]


def test_gb_scope_uses_the_standard_wording_for_hazardous_chemicals(full):
    """国标排除的是“危险化学品生产、经营（带储存）企业”，不能简写成凡是危化品经营都不适用。"""
    svc = Service(full)
    svc.today = "2026-11-17"
    p = svc.regulation_lookup("危化品经营企业的储罐清理属于有限空间作业吗，按国标要先检测哪些气体？")
    gb = [s for s in p.get("适用范围", []) if "GB 46768" in s]
    assert gb and "危险化学品生产、经营（带储存）企业" in gb[0] and "危险化学品生产经营" not in gb[0]
    warn = " ".join(p.get("范围提示", []))
    assert "带储存的经营企业" in warn and "不带储存的经营企业不属于这一排除" in warn


def test_direct_alarm_value_question_gets_both_units_in_one_sentence(full):
    """最直接的问法也要给出成对单位的那一句，不能只留一段压扁的表格文字；点了哪种气体就只给哪种。"""
    svc = Service(full)
    svc.today = "2026-11-17"
    p = svc.regulation_lookup("硫化氢报警值是多少？")
    assert [t["项目"] for t in p["数值界限"]] == ["硫化氢"]
    assert any("10 mg/m³，换算成体积比是 7 ppm" in s for s in p["作答要点"]["必须写"])
    co = svc.regulation_lookup("一氧化碳报警值")
    assert [t["项目"] for t in co["数值界限"]] == ["一氧化碳"]
    assert "数值界限" not in svc.regulation_lookup("监护人能不能下去帮一把？")


def test_r23_plain_report_marks_each_point_and_gas_without_false_safe_summary(kg):
    def mixed_bad(f):
        # 第 1 点缺氧，第 2 点缺一氧化碳读数，第 3 点可燃气与硫化氢超限，且均勾了“合格”
        f["gas"]["initial"] = [
            {"position": "上", "time": "2026-06-03 08:32", "O2": 18.2, "LEL": 0, "H2S": 1, "CO": 0, "verdict": "合格"},
            {"position": "中", "time": "2026-06-03 08:34", "O2": 20.8, "LEL": 0, "H2S": 1, "CO": None, "verdict": "合格"},
            {"position": "下", "time": "2026-06-03 08:36", "O2": 20.5, "LEL": 15, "H2S": 12, "CO": 2, "verdict": "合格"},
        ]

    jid = load_job(kg, job_id="R23-MIXED", mutate=mixed_bad)
    rep = Service(kg).job_check_plain(jid)
    assert rep["结论"] == "不得作业"
    verdict_item = next(p for p in rep["否决项问题"] if p["义务编号"] == "OB.GB46768-2025.5.9.1.verdict")
    seen_text = "\n".join(verdict_item["材料里看到的"])
    assert "氧含量（%） 18.2（超限：低于下限 19.5%）" in seen_text
    assert "一氧化碳（ppm） 未填写（缺证）" in seen_text
    assert "可燃气体（%LEL） 15（超过限值 10 %LEL）" in seen_text
    assert "硫化氢（ppm） 12（超过限值 7 ppm）" in seen_text
    assert "氧含量（%） 20.8（合格）" in seen_text
    assert "未超过限值" not in seen_text
    assert "未超过限值" not in rep["答复草稿"]
