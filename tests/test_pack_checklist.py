"""作答要点：真实罚则分档、问题多方面与依据边界。"""
import re
from pathlib import Path

import pytest

from shenru.api import Service
from shenru.pack import split_aspects, split_penalty
from shenru.store import Store

ROOT = Path(__file__).resolve().parents[1]


def penalty_lead(doc, article):
    text = (ROOT / "data" / "seed" / "norms" / f"{doc}.md").read_text(encoding="utf-8")
    line = next(line for line in text.splitlines() if line.startswith(article + "条"))
    return re.sub(r"^.*?条[\s\u00a0　]*", "", line).rstrip("：:")


@pytest.mark.parametrize("doc,article,required", [
    ("MEM13-2023", "第十九", ["5万元以下", "5万元以上20万元以下", "1万元以上2万元以下", "情节严重", "构成犯罪"]),
    ("MEM13-2023", "第二十", ["10万元以下", "10万元以上20万元以下", "2万元以上5万元以下"]),
    ("MEM13-2023", "第二十一", ["5万元以下", "1万元以下"]),
    ("WSL-2021", "第九十七", ["十万元以下", "十万元以上二十万元以下", "二万元以上五万元以下"]),
    ("WSL-2021", "第一百零一", ["十万元以下", "十万元以上二十万元以下", "二万元以上五万元以下", "构成犯罪"]),
    ("WSL-2021", "第一百零七", ["批评教育", "处分", "构成犯罪"]),
    ("SAWS59-2015", "第二十八", ["5万元以下", "5万元以上20万元以下", "1万元以上2万元以下", "情节严重"]),
    ("SAWS59-2015", "第二十九", ["5万元以下", "5万元以上10万元以下", "1万元以上2万元以下"]),
    ("SAWS59-2015", "第三十", ["3万元以下", "1万元以下"]),
])
def test_split_penalty_preserves_actual_stages(doc, article, required):
    lead = penalty_lead(doc, article)
    parts = split_penalty(lead)
    assert parts and all(isinstance(part, str) and part.strip() for part in parts)
    for phrase in required:
        assert any(phrase in part for part in parts), (doc, article, phrase, parts)
    for condition in ("逾期未改正", "情节严重", "构成犯罪"):
        if condition not in lead:
            assert all(condition not in part for part in parts)
    if "逾期未改正" in lead and "直接责任人员" in lead:
        # 人员罚款如果拆成独立句，必须承接原文的逾期条件。
        person = [part for part in parts if "直接责任人员" in part]
        assert person and all("逾期未改正" in part for part in person)


def test_aspects_distinguish_ventilation_and_protection():
    aspects = split_aspects("清淤作业时通风和人员穿戴防护装备怎么安排？")
    assert len(aspects) >= 2
    assert len({name for name, _ in aspects}) >= 2
    assert any("通风" in query for _, query in aspects)
    assert any("穿戴" in query or "防护" in query for _, query in aspects)


def test_single_aspect_is_not_split():
    aspects = split_aspects("有限空间作业通风需要注意什么？")
    assert len(aspects) <= 1


def test_empty_store_returns_no_basis_without_invented_references():
    svc = Service(Store())
    svc.today = "2026-11-17"
    pack = svc.regulation_lookup("有限空间作业有何规定？")
    required = pack["作答要点"]["必须写"]
    assert len(required) == 1 and "没有找到" in required[0]
    assert "范围" in required[0]
    assert "不要补充" in required[0] and "法规" in required[0]


def test_required_checklist_preserves_comparison(full):
    svc = Service(full)
    svc.today = "2026-11-17"
    pack = svc.regulation_lookup("有限空间作业进入条件中有毒有害气体浓度不大于多少？")
    required = pack["作答要点"]["必须写"]
    assert any("不大于" in line and "GB46768-2025#" in line for line in required)
    assert not any("低于" in line and "有毒有害气体" in line for line in required)


def test_required_checklist_pairs_both_gas_units(full):
    svc = Service(full)
    svc.today = "2026-11-17"
    pack = svc.regulation_lookup("一氧化碳报警值质量浓度和 ppm 各是多少？")
    required = pack["作答要点"]["必须写"]
    assert any("30 mg/m³" in line and "25 ppm" in line for line in required)
    assert any("【" in line and "】" in line for line in required)


def test_parent_clause_includes_its_separately_stored_list(full):
    from shenru.pack import Pack
    text = Pack(Service(full))._sentence("GB46768-2025#5.12.2")
    assert "全身式安全带" in text and "供气式长管呼吸器" in text
    assert "自给开路式压缩空气呼吸器" in text and "正压式自给闭路压缩氧气呼吸器" in text


def test_each_retrieved_aspect_is_in_required(full):
    svc = Service(full)
    svc.today = "2026-11-17"
    pack = svc.regulation_lookup("清淤作业时通风和穿戴防护装备分别如何安排？")
    required = "\n".join(pack["作答要点"]["必须写"])
    assert len(pack["分别检索的方面"]) >= 2
    for aspect in pack["分别检索的方面"]:
        assert aspect["最相关依据"] in required


def test_named_law_penalty_keeps_the_relevant_paragraph(full):
    svc = Service(full)
    svc.today = "2026-11-17"
    pack = svc.regulation_lookup("按《安全生产法》，发包单位不签安全管理协议也不统一协调管理怎么罚？")
    required = "\n".join(pack["作答要点"]["必须写"])
    assert "WSL-2021#A49.P2" in required and "WSL-2021#A103.P2" in required
    assert "WSL-2021#A103.P1" not in required
    assert "逾期未改正的，责令停产停业整顿" in required


def test_linked_penalty_does_not_add_an_unrelated_penalty(full):
    svc = Service(full)
    svc.today = "2026-11-17"
    p = svc.regulation_lookup("工贸企业未经过确定的审批人批准就开工，13号令义务和罚则是什么？")
    text = "\n".join(p["作答要点"]["必须写"])
    assert "MEM13-2023#A21" in text
    assert "MEM13-2023#A20" not in text


def test_instance_compensation_cannot_be_inferred_from_a_penalty(full):
    svc = Service(full)
    svc.today = "2026-11-17"
    p = svc.regulation_lookup("本次事故工人能获赔多少钱？")
    assert "没有找到" in p
    assert len(p["作答要点"]["必须写"]) == 1
    assert "不要补充" in p["作答要点"]["必须写"][0]


def test_equipment_item_recursively_includes_nested_standards(full):
    from shenru.pack import Pack
    text = Pack(Service(full))._sentence("GB46768-2025#4.5.2.e")
    assert "GB6095" in text and "GB24543" in text and "GB2811" in text


def test_combustible_gas_question_does_not_refuse_as_gas_industry(full):
    svc = Service(full)
    svc.today = "2026-11-17"
    p = svc.regulation_lookup("国标规定的氧气和可燃气检测项目是什么？")
    assert "没有找到" not in p
    assert not any("燃气" in x for x in p.get("范围提示", []))


def test_generic_standard_name_focuses_the_requested_document(full):
    svc = Service(full)
    svc.today = "2026-11-17"
    p = svc.regulation_lookup("仅按国标，监护人怎样关注检测数据并与作业人沟通？")
    text = "\n".join(p["作答要点"]["必须写"])
    assert "GB46768-2025#6.3.2" in text
    assert "MEM13-2023#" not in text


def test_definitions_include_the_term_not_just_its_meaning(full):
    svc = Service(full)
    # 第三轮：定义问法筛选只提高调参题，默认关闭；保留显式启用的历史行为测试。
    svc.pack_disabled_rules = {"forms"}
    svc.today = "2026-11-17"
    p = svc.regulation_lookup("国标术语中发包单位、作业单位的定义是什么？")
    text = "\n".join(p["作答要点"]["必须写"])
    assert "GB46768-2025#3.4" in text and "GB46768-2025#3.5" in text
    assert "作业单位" in text and "发包单位" in text


def test_version_basis_includes_enactment_source(full):
    svc = Service(full)
    # 第三轮：定义问法筛选只提高调参题，默认关闭；保留显式启用的历史行为测试。
    svc.pack_disabled_rules = {"forms"}
    svc.today = "2026-11-17"
    p = svc.regulation_lookup("2025年工贸企业专门规章如何定义有限空间，旧规定是否废止？")
    text = "\n".join(p["作答要点"]["必须写"])
    assert "MEM13-2023#A3" in text and "MEM13-2023#A22" in text


def test_short_article_completes_other_paragraph_and_uses_parent_citation(full):
    from shenru.pack import Pack
    p = Pack(Service(full))
    text = p._sentence("MEM13-2023#A9.P1", complete_article=True)
    assert "未经培训合格不得参与" in text and "【MEM13-2023#A9】" in text
    # 罚款多款仍须保持精确出处。
    text = p._sentence("WSL-2021#A103.P2", complete_article=True)
    assert "【WSL-2021#A103.P2】" in text


def test_aspects_preserve_colloquial_clause_and_contrast_context():
    rows = dict(split_aspects("此前测过气。作业时通风怎样安排、测气记录怎样填写、身上穿戴有什么要求？"))
    assert "记录" in rows["气体检测"] and "此前" not in rows["气体检测"]
    rows = dict(split_aspects("台账已经登记；监护员在场，却进入容器参与作业。这样是否合规？"))
    assert "进入容器" in rows["安全监护"]


def test_entry_signature_is_a_distinct_aspect():
    rows = dict(split_aspects("逃生用品怎样携带，进入签字怎样办理？"))
    assert "进入确认" in rows and "个体防护" in rows


def test_penalty_item_inherits_parent_conditions_and_absent_stage_boundary(full):
    from shenru.pack import Pack
    p = Pack(Service(full))
    text = "\n".join(p._penalty_points("MEM13-2023#A21.P1.I2"))
    assert "5万元以下" in text and "1万元以下" in text and "未建立有限空间管理台账" in text
    assert "未列逾期加重、情节严重、犯罪独立档" in text
    assert "不代表" in text and "责任被免除" in text
    text = "\n".join(p._penalty_points("WSL-2021#A103.P2"))
    assert "没收违法所得" not in text


def test_short_section_closure_and_training_admission(full):
    from shenru.pack import Pack
    p = Pack(Service(full))
    assert "GB46768-2025#5.7.2" in {n.node_id for n in p._section_complements("GB46768-2025#5.7.1", "2026-11-17")}
    assert "GB46768-2025#4.4.3" in {n.node_id for n in p._section_complements("GB46768-2025#4.4.1", "2026-11-17")}
    assert len(p._section_complements("GB46768-2025#6.2.3", "2026-11-17")) == 0


def test_named_amended_clause_has_enactment_basis_and_time_boundary(full):
    svc = Service(full)
    svc.today = "2026-11-17"
    p = svc.regulation_lookup("《安全生产法》第八条第一款修改前的原文是什么？", date="2026-11-01")
    text = "\n".join(p["作答要点"]["必须写"])
    assert "NPCSC-20261106-amendment#施行条款" in text and "尚未施行" in text
    assert "不等于其他适用条款" in text


def test_pack_budget_preserves_whole_evidence_and_marks_deferred_citations():
    import json
    from shenru.pack import fit_budget
    lines = [f"第{i}项完整条件：" + "证据" * 3000 + f"。【DOC#A{i}】" for i in range(3)]
    p = fit_budget({"问题": "背景" * 5000, "作答要点": {"必须写": lines.copy(), "可以补充": []}})
    assert len(json.dumps(p, ensure_ascii=False)) <= 8500
    assert all(line in lines for line in p["作答要点"]["必须写"])
    assert p["需补取原文"] and "先调用 cite" in p["下一步"]


def test_requested_form_follows_existing_record_mapping(full):
    svc = Service(full)
    svc.today = "2026-11-17"
    p = svc.regulation_lookup("有限空间作业审批表里人员培训情况怎么填写？")
    assert any("GB46768-2025#附录D" in row and "考核合格" in row for row in p["作答要点"]["必须写"])


def test_future_standard_cover_is_not_lost_when_another_document_is_in_force(full):
    svc = Service(full)
    svc.today = "2026-11-17"
    p = svc.regulation_lookup("2026年3月，13号令与GB46768—2025哪个已施行？", date="2026-03-01")
    text = "\n".join(p["作答要点"]["必须写"])
    assert "GB46768-2025#封面" in text
    assert "尚未施行" in str(p)


def test_multiaspect_measurement_selects_operational_duty_not_just_verification(full):
    svc = Service(full)
    svc.today = "2026-11-17"
    p = svc.regulation_lookup("作业期间通风怎样安排、测气记录间隔和值怎样规定、穿戴有什么要求？")
    text = "\n".join(p["作答要点"]["必须写"])
    assert "每15min记录1个瞬时值" in text and "安全帽" in text


def test_old_form_comparison_keeps_boundary_of_other_duties(full):
    svc = Service(full)
    svc.today = "2026-11-17"
    p = svc.regulation_lookup("2025年还使用旧表记录专题培训，当前规章如何要求？")
    assert any("不等于其他适用条款" in row for row in p["作答要点"]["必须写"])
