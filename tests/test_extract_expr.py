"""候选表达式使用假模型测试，禁止访问义务金标和真实模型。"""
from pathlib import Path

import pytest
import yaml

from shenru.onto.expr_suggest import fact_catalog, suggest_expressions, validate_expressions


@pytest.fixture
def schema():
    return yaml.safe_load((Path(__file__).parents[1] / "data/seed/job_facts.schema.yaml").read_text(encoding="utf-8"))


class FakeClient:
    def __init__(self, *replies):
        self.replies = iter(replies)
        self.calls = []

    def chat_json(self, messages, *, json_schema, max_tokens):
        self.calls.append(list(messages))
        assert json_schema["required"] == ["applies_when", "check"]
        return next(self.replies)


def test_catalog_documents_gas_derivation_without_mutating_schema(schema):
    fields = {row["path"] for row in fact_catalog(schema)["fields"]}
    assert "gas.pre_entry[].O2" in fields
    assert "gas.reentry[].verdict" in fields
    assert "gas.during[].verdict" not in fields
    assert "pre_entry" not in schema["sections"]["gas"]
    assert any("prepare_facts" in note for note in fact_catalog(schema)["derived"])


@pytest.mark.parametrize("expression", [
    'all_of(gas.initial, "O2 > 19.5 and time <= entry.actual_start")',
    'all_of(gas.recheck, "O2 > 19.5")',
    'all_of(gas.pre_entry, "O2 > 19.5")',
    'count(training.records, "passed == true") > 0',
    'same(lookup(training.records, "person", permit.supervisor, "passed"), true)',
    'filled(permit.approver.name) and exists(emergency.plan)',
])
def test_legitimate_functions_and_scopes(schema, expression):
    assert validate_expressions({"check": expression}, schema) == {
        "syntax_valid": True, "paths_valid": True, "errors": []}


@pytest.mark.parametrize("expression,kind", [
    ('all_of(gas.initial, "invented > 0")', "paths_valid"),
    ('any_of(gas.initial, "O2 >>> 0")', "syntax_valid"),
    ('count(gas.initial, "unknown(O2)")', "syntax_valid"),
    ('lookup(training.records, "missing", permit.supervisor, "passed")', "paths_valid"),
    ('lookup(training.records, "person", permit.supervisor, "missing")', "paths_valid"),
    ('all_of(gas.during, "verdict == true")', "paths_valid"),
    ('all_of(gas.initial, "filled()")', "syntax_valid"),
    ('count(gas.initial, "O2 > 0", 3)', "syntax_valid"),
    ('exists(permit.no, ignored=true)', "syntax_valid"),
    ('gas.initial.O2 > 19.5', "paths_valid"),
    ('all_of(permit.no, "true")', "paths_valid"),
    ('all_of(gas.initial, "O2 is None")', "syntax_valid"),
    ('all_of(gas.initial, "O2[0]")', "syntax_valid"),
    ('all_of(gas.initial, "")', "syntax_valid"),
])
def test_rejects_hidden_invalid_expressions(schema, expression, kind):
    report = validate_expressions({"check": expression}, schema)
    assert report[kind] is False
    assert report["errors"]


def test_nested_scopes_shadow_outer_fields_and_allow_global_fallback():
    schema = {"sections": {"root": {"type": "list", "item": {
        "outer": "number", "details": {"type": "list", "item": {"value": "number"}},
        "shared": {"outer_field": "bool"}}}, "flag": "bool"}}
    inner = 'value > outer and flag'
    expr = f'all_of(root, {f"any_of(details, {inner!r})"!r})'
    assert validate_expressions({"check": expr}, schema)["errors"] == []
    schema["sections"]["root"]["item"]["details"]["item"]["shared"] = {"inner_field": "bool"}
    inner = 'shared.outer_field'
    expr = f'all_of(root, {f"any_of(details, {inner!r})"!r})'
    assert validate_expressions({"check": expr}, schema)["paths_valid"] is False


def test_retry_uses_feedback_and_keeps_attempts(schema):
    client = FakeClient({"applies_when": "true", "check": "made_up"},
                        {"applies_when": "true", "check": "permit.approver.signed"})
    result = suggest_expressions(client, {"text": "审批人应签字"}, schema)
    assert result["check"] == "permit.approver.signed"
    assert [row["paths_valid"] for row in result["attempts"]] == [False, True]
    assert "made_up" in client.calls[1][-1]["content"]
    assert len(client.calls) == 2


def test_twice_invalid_clears_both_expressions(schema):
    client = FakeClient({"applies_when": "job.outsourced", "check": "bad.path"},
                        {"applies_when": "job.outsourced", "check": 'all_of(gas.initial, "bad")'})
    result = suggest_expressions(client, {"text": "气体检测"}, schema)
    assert result["applies_when"] is result["check"] is None
    assert len(result["attempts"]) == 2
    assert result["paths_valid"] is False
    assert result["errors"]


def test_onsite_skips_model(schema):
    client = FakeClient()
    result = suggest_expressions(client, {"verify": "onsite"}, schema)
    assert result["skipped"] is True
    assert result["attempts"] == client.calls == []
    assert result["check"] is None


def test_first_valid_reply_stops(schema):
    client = FakeClient({"applies_when": "true", "check": "site.warning_sign"})
    result = suggest_expressions(client, {"text": "应有标志"}, schema)
    assert len(client.calls) == 1
    assert result["syntax_valid"] and result["paths_valid"]
