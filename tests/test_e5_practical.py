import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from eval import e5_practical as practical
from eval.e5_practical import evaluate, metrics, parse_verdict
from eval.practical_summary import cell


def verdict(grade):
    return {"grade": grade, "core": "核心结论", "core_correct": grade != "D",
            "issues": [], "reason": "理由"}


def test_parse():
    assert parse_verdict('```json\n' + json.dumps(verdict("B")) + '\n```') == verdict("B")


@pytest.mark.parametrize("change", [{"grade": "AB"}, {"grade": ""}, {"core_correct": 1},
                                    {"core": " "}, {"reason": None}, {"issues": {}},
                                    {"issues": [{"type": "漏要点", "detail": "例"}]},
                                    {"issues": [{"type": "漏关键条件", "detail": ""}]}])
def test_invalid(change):
    with pytest.raises(ValueError):
        parse_verdict(json.dumps(verdict("A") | change))


class Stub:
    def __init__(self, model, grades):
        self.model, self.grades, self.calls = model, iter(grades), []

    def judge(self, q, answer, own=None, peer=None):
        self.calls.append((own, peer))
        return verdict(next(self.grades))


@pytest.mark.parametrize("left,right,grade,disputed", [
    ("A", "B", "B", False), ("D", "C", "D", False), ("BB", "CA", "B", False),
    ("AC", "CC", "C", False), ("BB", "CC", "争议", True), ("AD", "DB", "D", True)])
def test_review(left, right, grade, disputed):
    judges = [Stub("主评", left), Stub("次评", right)]
    with ThreadPoolExecutor(2) as pool:
        r = evaluate({"id": "一", "type": "case"}, "回答", judges, pool)
    assert (r["grade"], r["disputed"]) == (grade, disputed)
    for j, own, peer in ((judges[0], left, right), (judges[1], right, left)):
        expected = [(None, None)] + ([(verdict(own[0]), verdict(peer[0]))] if len(own) > 1 else [])
        assert j.calls == expected


def test_metrics_with_empty_and_disputes():
    empty = evaluate({"id": "一", "type": "case"}, " \n", [], None)
    assert empty["grade"] == "无回答" and empty["initial"] is None
    rows = [empty] + [{"grade": g, "disputed": d} for g, d in (
        ("A", False), ("B", False), ("C", False), ("D", False), ("争议", True), ("D", True))]
    m = metrics(rows)
    assert [m[k] for k in ("题数", "A", "B", "C", "D", "无回答", "争议", "其中涉及D的争议")] == [7, 1, 1, 1, 2, 1, 2, 1]
    assert [m[k] for k in ("实用正确率", "争议按可用算", "误导率", "严重错误率")] == [2/7, 4/7, 1/7, 2/7]
    assert cell([dict(r, v1=None) for r in rows]).startswith("— ｜ 28.6%")
    assert metrics([])["实用正确率"] is None


def test_cache_retry_and_scope(tmp_path, monkeypatch):
    calls = []
    def complete(base, key, body, timeout):
        calls.append(json.loads(body))
        if len(calls) == 1:
            raise practical.JudgeRequestError(retryable=True, rate_limited=True)
        return json.dumps(verdict("A"))
    monkeypatch.setattr(practical, "_request_completion", complete)
    monkeypatch.setattr(practical.time, "sleep", lambda _: None)
    monkeypatch.setenv("MOCK_PRACTICAL", "test")
    service = ("模型", "测试地址", "MOCK_PRACTICAL")
    q = dict(id="一", question="题目", date="日期", industry="行业", type="范围",
             answer="结论", key_points=["要点"], must_not=["禁答"], quotes=["原文"])
    judge = practical.PracticalJudge(service, tmp_path)
    first = judge.judge(q, "答卷")
    assert len(calls) == 2 and judge.throttled.is_set()
    assert practical.PracticalJudge(service, tmp_path).judge(q, "答卷") == first and len(calls) == 2
    judge.judge(q, "答卷", first, verdict("C"))
    judge.judge(dict(q, date="另一天"), "答卷")
    assert len(calls) == 4
    assert len(list(tmp_path.glob("*.jsonl"))) == 2


def test_rule_registration_and_independent_cache():
    from eval.e5_qa import JUDGE_RULES, _cache_name, _rule_prompt
    assert "practical" in JUDGE_RULES
    assert _rule_prompt("practical").strip() == practical.RULE
    assert _rule_prompt("v1") == ""
    assert [_cache_name("评审", rule) for rule in JUDGE_RULES] == [
        "评审.jsonl", "评审-v2.jsonl", "评审-practical.jsonl", "评审-practical2.jsonl"]


def test_audit_reproducible_and_no_duplicate_questions():
    from eval.practical_summary import audit_sample
    def group(model, grade):
        return [{"model": model, "subset": "heldout", "id": str(i), "grade": grade,
                 "v1": {"strict": False}} for i in range(60)]
    results = {"甲": group("甲", "B"), "乙": group("乙", "C")}
    chosen = audit_sample(results)
    assert chosen == audit_sample({k: list(reversed(v)) for k, v in reversed(results.items())})
    assert len({r["id"] for r in chosen}) == 30
    assert [r["grade"] for r in chosen] == ["B"] * 20 + ["C"] * 10


def test_second_rule_and_issue_isolation(tmp_path, monkeypatch):
    from eval.e5_qa import _rule_prompt
    assert _rule_prompt("practical2") == practical.RULE + "\n\n" + practical.SUPPLEMENT + "\n"
    old = practical.instructions("practical")
    new = practical.instructions("practical2")
    assert new.startswith(_rule_prompt("practical2"))
    assert "附注不准确" not in old
    assert "附注不准确" in new.split("type 只能取以下之一：")[1]
    v = dict(verdict("B"), issues=[{"type": "附注不准确", "detail": "与本题无关的范围说明有误"}])
    encoded = json.dumps(v)
    assert parse_verdict(encoded, "practical2") == v
    with pytest.raises(ValueError):
        parse_verdict(encoded)
    q = {"id": "一", "type": "scope", "question": "题", "date": "", "industry": "",
         "answer": "标准", "key_points": [], "must_not": [], "quotes": []}
    monkeypatch.setattr(practical, "_request_completion", lambda *args: encoded)
    for _, _, key_name in practical.SERVICES:
        monkeypatch.setenv(key_name, "test")
    practical.score_file([q], {"一": {"answer": "答"}}, tmp_path, "样例", 1, rule="practical2")
    assert not (tmp_path / "样例.json").exists() and not (tmp_path / "缓存").exists()
    second = tmp_path / "第二版"
    assert len(list((second / "缓存").glob("*"))) == 2
    result = json.loads((second / "样例.json").read_text())
    assert result["规则"] == "practical2" and result["总体"]["附注不准确"] == 1
    annotated = {"左": v, "右": v}
    clear = {"左": verdict("A"), "右": verdict("A")}
    assert practical.annotation_count([{"initial": annotated, "review": clear},
                                       {"initial": clear, "review": annotated},
                                       {"initial": None, "review": None}]) == 1


def test_second_sample_includes_strict_pass_and_uses_new_seed():
    from eval.practical_summary import audit_sample
    records = [{"id": str(i), "model": "甲", "subset": "heldout", "grade": grade,
                "v1": {"strict": passed}}
               for i, (grade, passed) in enumerate([("B", False)] * 60 + [("C", True)] * 60)]
    selected = audit_sample({"甲": records}, rule="practical2")
    assert len({r["id"] for r in selected}) == 40
    assert all(not r["v1"]["strict"] and r["grade"] == "B" for r in selected[:20])
    assert all(r["grade"] == "C" for r in selected[20:30])
    assert all(r["v1"]["strict"] for r in selected[30:])
    assert selected[:20] != audit_sample({"甲": records})[:20]
    assert selected == audit_sample({"甲": list(reversed(records))}, rule="practical2")


def test_calibrated_summary_compares_versions_and_counts_final_notes():
    from eval.final_summary import SETS
    from eval.practical_summary import LABELS, tables
    strict = {"strict": True}
    old = {"id": "题", "type": "scope", "v1": strict, "grade": "A", "disputed": False}
    v = dict(verdict("C"), issues=[{"type": "附注不准确", "detail": "说明有误"}])
    new = dict(old, grade="C", initial={"甲": v, "乙": v}, review=None)
    before = {(m, s): [old] for m in LABELS for s, _ in SETS}
    after = {k: [new] for k in before}
    summary = tables(before, after)
    assert "| 100.0% | 100.0% / 0.0% / 0.0% | 0.0% / 100.0% / 0.0% | 1 |" in summary
    assert "| 新题合计 158 题 | 100.0% | 100.0% / 0.0% / 0.0% | 0.0% / 100.0% / 0.0% | 3 |" in summary
    after[next(iter(after))] = []
    with pytest.raises(ValueError):
        tables(before, after)
