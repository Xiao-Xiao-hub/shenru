"""第四轮 queries 与宽包的合成检查。"""
import json
import pytest

from shenru.api import Service
from shenru.store import valid_on


def test_queries_only_add_to_existing_required_items(full):
    svc = Service(full)
    svc.today = "2026-11-17"
    question = "有限空间作业有何规定？"
    baseline = svc.regulation_lookup(question)
    planned = svc.regulation_lookup(question, queries=["作业前气体检测的时间要求"])
    assert {k: v for k, v in planned.items() if k != "作答要点"} == {k: v for k, v in baseline.items() if k != "作答要点"}
    assert set(baseline["作答要点"]["必须写"]) <= set(planned["作答要点"]["必须写"])
    assert planned["作答要点"]["可以补充"][:len(baseline["作答要点"]["可以补充"])] == baseline["作答要点"]["可以补充"]
    assert len(planned["作答要点"]["必须写"]) == len(set(planned["作答要点"]["必须写"]))


def test_budget_default_is_compatible_and_wide_pack_stays_bounded(full):
    svc = Service(full)
    svc.today = "2026-11-17"
    question = "作业期间通风怎样安排、测气记录间隔和值怎样规定、穿戴有什么要求？"
    default = svc.regulation_lookup(question)
    assert svc.regulation_lookup(question, budget=8500) == default
    wide = svc.regulation_lookup(question, budget=16000)
    assert set(default["作答要点"]["必须写"]) == set(wide["作答要点"]["必须写"])
    assert len(wide["作答要点"]["可以补充"]) > len(default["作答要点"]["可以补充"])
    assert len(json.dumps(wide, ensure_ascii=False)) <= 16000


def test_tiny_budget_and_budget_rule_early_path(full):
    svc = Service(full)
    assert svc.regulation_lookup("有限空间作业有何规定？", budget=2) == {}
    with pytest.raises(ValueError):
        svc.regulation_lookup("有限空间作业有何规定？", budget=1)
    svc.pack_disabled_rules = {"budget"}
    result = svc.regulation_lookup("有限空间作业有何规定？", queries=["作业前气体检测的时间要求"])
    assert "作答要点" in result


def test_each_query_uses_same_day_and_its_first_distinct_clause(full, monkeypatch):
    svc = Service(full)
    day = "2024-06-01"
    base = svc.regulation_lookup("Ω", date=day)
    displayed = json.dumps(base, ensure_ascii=False)
    candidates = [n for n in full.nodes("Clause") if n.props.get("kind") == "para"
                  and 0 < len(n.props.get("text", "")) < 80 and n.node_id not in displayed
                  and valid_on(n.valid_from, n.valid_to, day)][:2]
    assert len(candidates) == 2
    points = ["独立依据甲", "独立依据乙"]
    original_rank = svc._rank
    calls = []
    def rank(query, date, types):
        if query not in points:
            return original_rank(query, date, types)
        calls.append((query, date))
        return [(2, candidates[0]), (1, candidates[1])]
    monkeypatch.setattr(svc, "_rank", rank)
    result = svc.regulation_lookup("Ω", date=day, queries=points)
    assert calls == [(point, day) for point in points]
    required = "\n".join(result["作答要点"]["必须写"])
    assert all(f"【{n.node_id}】" in required for n in candidates)
