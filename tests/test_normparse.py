from pathlib import Path

from shenru.assets.normparse import cn2int, normalize_pdf_text, parse_gb, parse_statute

SEED = Path(__file__).parent.parent / "data/seed/gb46768-2025.pdftext.txt"


def gb():
    text = normalize_pdf_text(SEED.read_text(encoding="utf-8"), running_head="GB46768—2025")
    return {c.no: c for c in parse_gb(text, "GB46768-2025")}


def test_cn2int():
    assert [cn2int(x) for x in ("八", "十", "十二", "二十", "三十五", "一百零三", "一百一十四")] == [8, 10, 12, 20, 35, 103, 114]


def test_gb_structure_complete():
    c = gb()
    assert len(c) == 158
    # 章节连续：第 4 章 7 节、第 5 章 12 节、第 6 章 3 节
    assert [n for n in c if n.count(".") == 1 and n.startswith("5.")] == [f"5.{i}" for i in range(1, 13)]
    assert all(f"附录{x}" in c for x in "ABCDEFG")
    assert c["4.1"].kind == "section" and c["4.1"].title == "管理台账"


def test_gb_split_numbers_are_rejoined():
    c = gb()
    assert c["5.9.1.a"].text == "氧含量为19.5% VOL~23.5% VOL;"
    assert "GB/T3836.1" in c["4.5.2.a"].text
    assert c["5.9.2"].text.startswith("初始检测结果不符合5.9.1所有条件的")


def test_gb_nested_items_and_parents():
    c = gb()
    assert c["4.5.2.c.1"].parent == "4.5.2.c" and c["4.5.2.c"].parent == "4.5.2"
    assert c["4.5.2"].children[:3] == ["4.5.2.a", "4.5.2.b", "4.5.2.c"]
    assert c["4.5.2.e.8"].text == "安全帽应符合GB2811的规定。"


def test_gb_terms_and_sections_with_body():
    c = gb()
    assert c["3.7"].title.startswith("监护人") and c["3.7"].text == "在有限空间外对有限空间作业进行监护的人员。"
    assert c["5.3"].text.startswith("作业负责人应对实施作业的全体人员进行安全交底")
    assert c["8.2"].text.endswith("对第5章涉及的作业前安全技术要求进行验证。")


def test_gb_page_noise_removed():
    c = gb()
    assert "GB46768" not in c["4.4.1"].text and c["4.4.1"].text.endswith("专题安全培训。")
    assert c["4.5.2.g"].text.endswith("照明灯具额定电压不应超过12V。")


STATUTE = """工贸企业有限空间作业安全规定
第一章　总则
第一条　为了规范作业，制定本规定。
第八条　工贸企业应当对有限空间作业实行审批：
（一）制定作业方案；
（二）明确人员职责。
未经审批不得作业。
第十二条　存在下列情形的，应当停止作业。
"""


def test_statute_articles_paras_items():
    c = {x.no: x for x in parse_statute(STATUTE, "MEM13-2023")}
    assert c["C1"].title == "总则" and c["A1"].parent == "C1"
    assert c["A8.P1"].text == "工贸企业应当对有限空间作业实行审批："
    assert c["A8.P1.I2"].text == "明确人员职责。" and c["A8.P1.I2"].label == "第八条第一款第（二）项"
    assert c["A8.P2"].text == "未经审批不得作业。" and c["A8.P2"].label == "第八条第二款"
    assert c["A8"].text.split("\n") == ["工贸企业应当对有限空间作业实行审批：", "（一）制定作业方案；", "（二）明确人员职责。", "未经审批不得作业。"]
    assert c["A12"].label == "第十二条" and c["A12"].anchor("MEM13-2023") == "MEM13-2023#A12"


def test_statute_skips_toc_and_ignores_second_copy():
    text = "某法\n目录\n第一章 总则\n第二章 保障\n第一章 总则\n第一条 立法目的。\n第二章 保障\n第二条 保障要求。\n附件\n第一条 立法目的（PDF\n折行版）。\n"
    c = {x.no: x for x in parse_statute(text, "X")}
    assert list(c) == ["C1", "A1", "A1.P1", "C2", "A2", "A2.P1", "A2.P2"] or list(c) == ["C1", "A1", "A1.P1", "C2", "A2", "A2.P1"]
    assert c["A1.P1"].text == "立法目的。" and c["A2"].parent == "C2"
