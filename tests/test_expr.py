import pytest

from shenru.reason.expr import ExprError, evaluate, validate

FACTS = {
    "permit": {
        "space_name": {"v": "1号污水调节池", "a": "J1.permit#space_name"},
        "approver": {"signed": {"v": True, "a": "J1.permit#approver"}, "time": "2026-06-03 08:10"},
        "supervisor": {"signed": True},
        "outsourced": False,
    },
    "gas": {
        "initial": [
            {"position": "上", "time": "2026-06-03 08:30", "O2": {"v": 20.8, "a": "J1.gas#r1.O2"}, "LEL": 0, "H2S": 2, "CO": 3},
            {"position": "中", "time": "2026-06-03 08:32", "O2": 20.6, "LEL": 0, "H2S": 4, "CO": 3},
            {"position": "下", "time": "2026-06-03 08:35", "O2": 19.1, "LEL": 1, "H2S": 12, "CO": 5},
        ],
        "space_name": "1 号污水调节池",
    },
    "entry": {"time": "2026-06-03 09:00"},
}
TABLES = {"gas_alarm_ppm": {"H2S": 7, "CO": 25}}


def test_path_and_compare():
    r = evaluate("permit.approver.signed == True and permit.outsourced == False", FACTS)
    assert r.value is True
    assert "permit.approver.signed" in r.used and "J1.permit#approver" in r.anchors


def test_missing_is_unknown_and_recorded():
    r = evaluate("permit.approver.signed == True and briefing.signed == True", FACTS)
    assert r.value is None
    assert r.missing == {"briefing.signed"}


def test_false_dominates_unknown_in_and():
    r = evaluate("permit.outsourced == True and briefing.signed == True", FACTS)
    assert r.value is False
    assert "briefing.signed" in r.missing  # 不短路：缺失的证据也要报告


def test_true_dominates_unknown_in_or():
    assert evaluate("permit.outsourced == False or briefing.signed == True", FACTS).value is True


def test_all_of_threshold_fails_on_one_point():
    r = evaluate("all_of(gas.initial, 'O2 >= 19.5 and O2 <= 23.5')", FACTS)
    assert r.value is False
    assert "gas.initial[2].O2" in r.used and "J1.gas#r1.O2" in r.anchors


def test_all_of_with_limit_table():
    r = evaluate("all_of(gas.initial, 'H2S <= limit(\"gas_alarm_ppm\", \"H2S\")')", FACTS, TABLES)
    assert r.value is False and "gas_alarm_ppm:H2S" in r.limits


def test_count_and_any_of():
    assert evaluate("count(gas.initial) >= 3", FACTS).value is True
    assert evaluate("any_of(gas.initial, 'position == \"下\"')", FACTS).value is True
    assert evaluate("count(gas.recheck) >= 1", FACTS).value is None


def test_item_scope_falls_back_to_global():
    r = evaluate("all_of(gas.initial, 'minutes_between(time, entry.time) <= 30')", FACTS)
    assert r.value is True


def test_time_order_and_same_normalizes_spaces():
    assert evaluate("minutes_between(permit.approver.time, entry.time) > 0", FACTS).value is True
    assert evaluate("same(permit.space_name, gas.space_name)", FACTS).value is True


def test_exists_and_filled():
    assert evaluate("exists(briefing)", FACTS).value is False
    assert evaluate("filled(permit.space_name) and not filled(permit.content)", FACTS).value is True
    r = evaluate("filled(briefing.signed)", FACTS)      # 整份交底记录都没有 → 缺证据，而不是“没填”
    assert r.value is None and r.missing == {"briefing.signed"}


def test_empty_expr_is_true():
    assert evaluate("", FACTS).value is True


def test_rejects_unsafe_syntax():
    for bad in ("__import__('os').system('x')", "permit.__class__", "[x for x in gas.initial]", "lambda: 1"):
        assert validate(bad) is not None or evaluate(bad, FACTS).value is None
    with pytest.raises(ExprError):
        evaluate("open('x')", FACTS)


PEOPLE = {
    "job": {"date": "2026-06-03"},
    "people": {"all": [{"name": "张三", "role": "作业人"}, {"name": "李四", "role": "监护人"}]},
    "permit": {"operators": ["张三"], "attendant": "李四"},
    "briefing": {"attendees": ["张三", "李 四"]},
    "training": {"records": [{"person": "张三", "date": {"v": "2025-01-10", "a": "T#1"}, "passed": True},
                             {"person": "李四", "date": "2026-03-01", "passed": True}]},
}


def test_lookup_joins_across_lists_and_reports_which_record():
    r = evaluate("all_of(people.all, 'days_between(lookup(training.records, \"person\", name, \"date\"), job.date) <= 365')", PEOPLE)
    assert r.value is False and "training.records[0].date" in r.used and "T#1" in r.anchors


def test_lookup_missing_person_is_unknown():
    r = evaluate("lookup(training.records, 'person', '王五', 'passed') == True", PEOPLE)
    assert r.value is None and r.missing == {"training.records[person=王五].passed"}


def test_subset_disjoint_contains():
    assert evaluate("subset(permit.operators, briefing.attendees)", PEOPLE).value is True
    assert evaluate("disjoint(permit.operators, permit.attendant)", PEOPLE).value is True
    assert evaluate("contains(briefing.attendees, permit.attendant)", PEOPLE).value is True
    assert evaluate("subset(permit.operators, nothing.here)", PEOPLE).value is None


def test_filled_inside_item_is_false_when_field_blank_and_unknown_when_join_misses():
    recs = {"gas": {"initial": [{"O2": 20.9, "LEL": 0}, {"O2": 20.8}]}, "training": {"records": [{"person": "张三", "date": "2026-01-01"}]},
            "people": {"all": [{"name": "张三"}, {"name": "李四"}]}}
    assert evaluate("all_of(gas.initial, 'filled(O2) and filled(LEL)')", recs).value is False          # 记录在，这一栏没填 → 不满足
    r = evaluate("all_of(people.all, 'filled(lookup(training.records, \"person\", name, \"date\"))')", recs)
    assert r.value is None and "training.records[person=李四].date" in r.missing                       # 查不到这个人的记录 → 缺证据


def test_r22_predicated_count_propagates_unknown_across_threshold():
    facts = {
        "training": {
            "records": [
                {"person": "甲", "passed": True},
                {"person": "乙", "passed": None},
                {"person": "丙", "passed": False},
            ]
        }
    }
    # 命中区间 [1, 2]：>= 1 确定为真，>= 2 跨界未知（传递缺失字段），>= 3 确定为假
    assert evaluate("count(training.records, 'passed == True') >= 1", facts).value is True
    r_cross = evaluate("count(training.records, 'passed == True') >= 2", facts)
    assert r_cross.value is None and "training.records[1].passed" in r_cross.missing
    assert evaluate("count(training.records, 'passed == True') >= 3", facts).value is False
    assert evaluate("count(training.records, 'passed == True') == 1", facts).value is None
    assert evaluate("count(training.records, 'passed == True') == 0", facts).value is False
    # 算术缩放后仍传递区间 [15, 30]
    assert evaluate("count(training.records, 'passed == True') * 15 >= 15", facts).value is True
    assert evaluate("count(training.records, 'passed == True') * 15 >= 30", facts).value is None
    assert evaluate("count(training.records, 'passed == True') * 15 >= 45", facts).value is False
