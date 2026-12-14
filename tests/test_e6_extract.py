"""用人工构造的小数据验证指标分母，不触碰实测金标。"""
import copy
import importlib.util
import json
from pathlib import Path

import pytest

from shenru.onto.extract import extract, identify
from shenru.assets.normparse import Clause
from test_extract import ONTO, FakeClient, answer

spec = importlib.util.spec_from_file_location("e6", Path(__file__).parents[1] / "eval/e6_extract.py")
e6 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(e6)


def test_metrics_count_missed_and_abstentions():
    gold = [{"clause": "a", **answer()}, {"clause": "b", **answer()}]
    candidates = [{"clause": "a", **answer(), "rule": answer(element="作业审批"), "llm": answer(), "queue": "review"}]
    identified = e6.identification_metrics(candidates, gold)
    assert identified["precision"] == 1 and identified["recall"] == .5
    metrics, rows = e6.field_metrics(candidates, gold, ONTO)
    assert metrics["consensus"]["element"]["rate"] == 0
    assert metrics["consensus"]["element"]["coverage"] == 0
    confidence = e6.confidence_metrics(candidates, gold, rows)
    assert confidence["after_low_review_on_detected"]["rate"] == 1
    assert confidence["after_low_review_end_to_end"]["rate"] == .5


def test_local_resource_endpoint_follows_port():
    from shenru.llm.client import LLMClient
    assert e6.ollama_root(LLMClient(base_url="http://127.0.0.1:11436/v1")) == "http://127.0.0.1:11436"
    assert e6.ollama_root(LLMClient(base_url="https://api.deepseek.com/v1")) is None


def test_multiple_gold_rows_no_best_match_and_high_false_positive():
    gold = [{"clause": "a", **answer()}, {"clause": "a", **answer(modality="MUST_NOT")}]
    candidates = [{"clause": key, **answer(), "rule": answer(), "llm": answer(), "queue": "batch"} for key in ("a", "extra")]
    metrics, rows = e6.field_metrics(candidates, gold, ONTO)
    assert metrics["llm"]["modality"]["rate"] == .5
    assert e6.identification_metrics(candidates, gold)["gold_unique_clauses"] == 1
    c = e6.confidence_metrics(candidates, gold, rows)
    assert c["after_low_review_end_to_end"]["rate"] == 1/3


def test_null_expression_cannot_pass_behavior():
    g = {"obligations": [{"clause": "a", "check": "permit.approved == true"}]}
    c = [{"clause": "a", "check": None, "verify": "document", "expression": {
        "attempts": [{"syntax_valid": True, "paths_valid": True}], "syntax_valid": True, "paths_valid": True}}]
    r = e6.expression_metrics(c, g, [{"name": "例", "facts": {"permit": {"approved": True}}}])
    assert r["final_syntax"]["rate"] == 1 and r["usable"]["rate"] == 0
    assert r["behavior"]["rate"] == 0


def test_variant_inputs_independent():
    base = e6.read_yaml(e6.SEED / "sample_jobs/sewage-ok.yaml")["facts"]
    before = copy.deepcopy(base)
    jobs = e6.test_jobs(base)
    assert len(jobs) >= 13 and len({x["mutation"]["path"] for x in jobs[1:]}) == len(jobs)-1
    assert base == before and jobs[0]["facts"] == before


def test_extraction_never_reads_gold(monkeypatch):
    original = Path.read_text
    opened = []
    def checked(path, *args, **kwargs):
        opened.append(str(path))
        if "obligations." in path.name:
            raise AssertionError("抽取试图读取金标")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "read_text", checked)
    rows = extract([Clause("X", "X", "作业单位应开展培训。", "clause")], ONTO, doc="SYNTHETIC",
                   client=FakeClient(answer(), answer()))
    assert rows[0]["queue"] == "batch"
    assert opened == []


def test_one_review_edit_cannot_satisfy_conflicting_gold_rows():
    gold = [{"clause": "a", **answer()}, {"clause": "a", **answer()},
            {"clause": "a", **answer(modality="MUST_NOT")}, {"clause": "missed", **answer()}]
    candidates = [{"clause": "a", **answer(), "rule": answer(), "llm": answer(), "queue": "review"},
                  {"clause": "extra", **answer(), "rule": answer(), "llm": answer(), "queue": "batch"}]
    _, rows = e6.field_metrics(candidates, gold, ONTO)
    result = e6.confidence_metrics(candidates, gold, rows)
    assert result["repairable_low_review_gold_rows"] == 2
    assert result["after_low_review_end_to_end"] == {"correct": 2, "total": 5, "rate": .4}
    assert result["after_low_review_on_detected"]["rate"] == .5
    assert result["after_low_review_split_upper_bound"]["rate"] == .6


def test_blank_check_is_missing_and_engine_denominator_includes_missed_gold():
    gold = {"obligations": [{"clause": "a", "check": "true"}, {"clause": "missed", "check": "true"}]}
    candidates = [{"clause": "a", "check": " \t\n", "verify": "document"}]
    jobs = [{"name": "合成", "facts": {}}]
    result = e6.expression_metrics(candidates, gold, jobs)
    assert result["usable"]["correct"] == 0
    assert result["behavior"] == {"correct": 0, "total": 1, "rate": 0}
    assert result["engine_behavior_end_to_end"] == {"correct": 0, "total": 2, "rate": 0}
    assert result["details"][0]["check_states"][0]["suggested"] == "未建议"
    assert candidates[0]["check"] == " \t\n"


def test_engine_behavior_counts_wrong_applicability():
    result = e6.expression_metrics(
        [{"clause": "a", "check": "true", "applies_when": "false", "verify": "document"}],
        {"obligations": [{"clause": "a", "check": "true", "applies_when": "true"}]},
        [{"name": "合成", "facts": {}}])
    assert result["behavior"]["rate"] == 1
    assert result["engine_behavior_end_to_end"]["rate"] == 0


def test_rescore_cli_preserves_extraction_and_never_initializes_model(tmp_path, monkeypatch):
    report = {
        "status": "实测完成", "document": "GB46768-2025", "backend": "synthetic", "model": "fake",
        "candidates": [{"clause": "a", **answer(), "rule": answer(), "llm": answer(),
                        "queue": "review", "check": "   ", "applies_when": "true"}],
        "calls": [{"synthetic": True}], "source_hashes": {"historical": "unchanged"},
        "resources": {"mean_seconds_per_candidate": 1.0, "model_vram_peak_mib": None,
                      "total_tokens": 10, "calls": 1, "cache_hits": 0, "usage_missing_calls": 0},
        "test_jobs": [{"name": "合成", "facts": {}}], "config": {"expressions": True},
    }
    path = tmp_path / "e6-synthetic.json"
    e6.write_json(path, report)
    e6.write_json(tmp_path / "e6-preflight-synthetic.json", {"status": "连通性探测"})

    def synthetic_yaml(path):
        if path.name == "ontology.yaml":
            return ONTO
        assert path.name == "obligations.gb46768.yaml"
        return {"obligations": [{"clause": "a", **answer(), "check": "true"}]}

    def forbid_client(*args, **kwargs):
        raise AssertionError("重算不能初始化或调用模型")

    monkeypatch.setattr(e6, "read_yaml", synthetic_yaml)
    monkeypatch.setattr(e6, "LLMClient", forbid_client)
    monkeypatch.setattr(e6.sys, "argv", ["e6_extract.py", "--rescore", str(path)])
    e6.main()
    rescored = json.loads(path.read_text(encoding="utf-8"))
    for key in ("candidates", "calls", "resources", "source_hashes", "test_jobs", "config"):
        assert rescored[key] == report[key]
    assert len(rescored["scoring_source_sha256"]) == 64 and rescored["rescored"]
    assert rescored["expressions"]["usable"]["correct"] == 0
    summary = (tmp_path / "e6-summary.md").read_text(encoding="utf-8")
    assert "check 匹配行为率" in summary and "端到端引擎率" in summary
    assert "（0/1）" in summary
    assert "e6-preflight" not in summary


@pytest.mark.parametrize("fail", [False, True])
def test_preflight_calls_are_saved_separately_even_on_failure(tmp_path, fail):
    class ProbeClient:
        model = "synthetic"

        def __init__(self):
            self.calls = [{"previous": True}]

        def chat_json(self, *args, **kwargs):
            self.calls.append({"probe": True, "total_tokens": 5})
            if fail:
                raise RuntimeError("合成失败")
            return {"ready": True}

    client = ProbeClient()
    if fail:
        with pytest.raises(RuntimeError, match="合成失败"):
            e6.probe_model(client, tmp_path, "synthetic")
    else:
        e6.probe_model(client, tmp_path, "synthetic")
    paths = list(tmp_path.glob("e6-preflight-*.json"))
    assert len(paths) == 1
    record = json.loads(paths[0].read_text(encoding="utf-8"))
    assert record["status"] == "连通性探测"
    assert record["calls"] == [{"probe": True, "total_tokens": 5}]
    assert record["error"] == ("RuntimeError" if fail else None)
