from shenru.assets.citation import resolve

CASE1 = ("上述行为违反了《中华人民共和国安全生产法》第三十五条，《工贸企业有限空间作业安全规定》第十一条、第十三条的规定。"
         "北辰区应急管理局依据《工贸企业有限空间作业安全规定》第十九条第一项、第二项的规定，责令该公司限期改正")


def ids(text, store, date):
    return [(c.node_id, c.exact) for c in resolve(text, store, date)]


def test_real_bulletin_sentence(full):
    got = resolve(CASE1, full, "2024-07-06")
    assert [c.node_id for c in got] == ["WSL-2021#A35", "MEM13-2023#A11", "MEM13-2023#A13",
                                        "MEM13-2023#A19.P1.I1", "MEM13-2023#A19.P1.I2"]
    assert got[3].label == "第十九条第一款第（一）项" and all(c.exact for c in got)


def test_para_and_item_forms(full):
    t = "违反了《工贸企业有限空间作业安全规定》第七条第三款的规定，依据《工贸企业有限空间作业安全规定》第二十一条第（三）项"
    assert ids(t, full, "2024-01-15") == [("MEM13-2023#A7.P3", True), ("MEM13-2023#A21.P1.I3", True)]
    t2 = "违反了《工贸企业有限空间作业安全规定》第六条第一款的规定。依据《工贸企业有限空间作业安全规定》第二十一条第二项的规定"
    assert ids(t2, full, "2024-05-21") == [("MEM13-2023#A6.P1", True), ("MEM13-2023#A21.P1.I2", True)]


def test_version_chosen_by_date(full):
    t = "违反了《工贸企业有限空间作业安全管理与监督暂行规定》第八条的规定"
    assert ids(t, full, "2019-03-01") == [("SAWS59-2015#A8", True)]
    assert ids(t, full, "2014-03-01") == [("SAWS59-2013#A8", True)]
    late = resolve(t, full, "2025-03-01")[0]        # 59 号令 2024-01-01 已废止：仍解析到它，但标明当时已失效
    assert late.node_id == "SAWS59-2015#A8" and late.in_force is False and "不在有效期内" in late.reason
    early = resolve("违反了《工贸企业有限空间作业安全规定》第七条", full, "2023-03-01")[0]   # 13 号令当时还没施行
    assert early.node_id is None and "未入库" in early.reason


def test_tolerates_name_variants_seen_in_real_decisions(full):
    for name in ("有限空间作业安全管理与监督暂行规定", "工矿企业有限空间作业安全管理与监督暂行规定",
                 "工贸企业有限空间作业安全管理与监督暂行规定（原国家安全生产监督管理总局令第59号）",
                 "工贸企业有限空间作业安全管理与监督暂行规定2015年修正版"):
        got = resolve(f"违反了《{name}》第十九条第（二）项", full, "2020-10-12")
        assert [c.node_id for c in got] == ["SAWS59-2015#A19.P1.I2"], name
    assert resolve("违反了《危险化学品安全管理条例》第二十条", full, "2020-10-12")[0].reason == "这部规定未入库"


def test_amended_clause_resolves_to_the_version_in_force(full):
    from shenru.evolve.amend import amendment_ops
    from shenru.evolve.impact import apply_change_set, new_change_set
    ops, _ = amendment_ops(full, "WSL-2021", [{"action": "replace", "article": 8, "para": 1, "new_text": "新条文。", "source": "x"}], "2026-11-06")
    apply_change_set(full, new_change_set(full, "t", "t", ops), "t")
    t = "依据《中华人民共和国安全生产法》第八条第一款"
    assert ids(t, full, "2026-06-01") == [("WSL-2021#A8.P1", True)]
    assert ids(t, full, "2026-12-01") == [("WSL-2021#A8.P1@20261106", True)]


def test_unknown_law_and_missing_clause_are_reported_not_guessed(full):
    got = resolve("违反了《河南省地下有限空间作业安全管理办法》第三十三条、《工贸企业有限空间作业安全规定》第九十九条", full, "2024-08-01")
    assert got[0].node_id is None and got[0].reason == "这部规定未入库"
    assert got[1].node_id is None and got[1].reason == "该版本里没有这一条"


def test_item_missing_falls_back_to_article_and_says_so(full):
    got = resolve("依据《工贸企业有限空间作业安全规定》第十一条第（五）项", full, "2024-08-01")
    assert got[0].node_id == "MEM13-2023#A11" and got[0].exact is False


def test_law_name_only_and_bracket_suffix(full):
    assert resolve("严格落实《工贸企业有限空间作业安全规定》，持续强化风险防控", full, "2024-08-01") == []
    assert ids("违反了《中华人民共和国安全生产法（2021年修正）》第四十一条第二款", full, "2023-08-01") == [("WSL-2021#A41.P2", True)]


def test_standard_cited_by_its_full_title_with_list_item_or_appendix(full):
    """标准常被写成“《GB 46768—2025 有限空间作业安全技术规范》5.9.1 c)”——编号加名称的全称，后面跟条号、列项或附录。"""
    got = {c.node_id for c in resolve(
        "依据《GB 46768—2025 有限空间作业安全技术规范》5.9.1 c)，以及《GB 46768—2025 有限空间作业安全技术规范》附录 C 表 C.1，"
        "还有《有限空间作业安全技术规范》（GB 46768—2025）第 6.3.1 条。", full, "2026-11-17")}
    assert got == {"GB46768-2025#5.9.1.c", "GB46768-2025#附录C", "GB46768-2025#6.3.1"}
