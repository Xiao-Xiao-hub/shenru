"""抽取规则、分歧队列、人工反馈与客户端的无模型行为测试。"""
import copy
import io
import json
from pathlib import Path

import pytest
import yaml

from shenru.assets.normparse import Clause, parse_gb, parse_statute
from shenru.llm.client import LLMClient
from shenru.onto.extract import (apply_review, extract, extract_llm, extract_rule, identify,
                                 reconcile, thresholds, to_change_set)

ROOT = Path(__file__).parents[1]
ONTO = yaml.safe_load((ROOT / "data/seed/ontology.yaml").read_text(encoding="utf-8"))


def unit(text, titles=None, parents=None):
    return {"clause": "X", "text": text, "parent_titles": titles or [], "parent_texts": parents or []}


class FakeClient:
    def __init__(self, *answers):
        self.answers = iter(answers)
        self.messages = []

    def chat_json(self, messages, **kwargs):
        self.messages.append(messages)
        return copy.deepcopy(next(self.answers))


@pytest.mark.parametrize("title", ["范围", "规范性引用文件", "术语和定义", "证实方法", "法律责任"])
def test_excluded_chapter(title):
    clauses = [Clause("1", "1", "", "chapter", title=title),
               Clause("1.1", "1.1", "作业单位应保存文件。", "clause", "1")]
    assert identify(clauses) == []


@pytest.mark.parametrize("text", ["应急管理部门应加强监督检查。", "县级以上地方各级应急管理部门应加强监管。",
    "有下列行为之一的，应责令改正，并处十万元罚款：", "本规定自某年某月某日起施行，应遵守。",
    "本标准适用于企业。", "应急救援能力是指救援水平。"])
def test_excluded_text(text):
    assert identify([Clause("X", "X", text, "clause")]) == []


def test_appendix_and_penalty_children():
    assert identify([Clause("附录A", "A", "单位应存档。", "appendix")]) == []
    clauses = parse_statute("第一条 有下列行为之一的，处五万元罚款：\n（一）未应当审批的。", "DEMO")
    assert identify(clauses) == []


def test_split_and_merge():
    text = "1 管理\n1.1 单位应满足以下要求：\na) 作业人应佩戴安全帽；\nb) 监护人不得离岗。\n1.2 单位应培训以下内容：\na) 作业知识；\nb) 应急处置。"
    found = identify(parse_gb(text, "DEMO"))
    assert [x["clause"] for x in found] == ["1.1.a", "1.1.b", "1.2"]
    assert "作业知识" in found[-1]["text"] and "应急处置" in found[-1]["text"]
    assert found[-1]["source_clauses"] == ["1.2", "1.2.a", "1.2.b"]


def test_statute_not_duplicate_article():
    assert [c["clause"] for c in identify(parse_statute("第一条 工贸企业应保存记录。", "DEMO"))] == ["A1.P1"]


def test_subject_modality_element_phase():
    r = extract_rule(unit("监护人员不得离开现场。", ["作业中安全要求", "安全监护"]), ONTO)
    assert (r["subject"], r["modality"], r["element"], r["phase"]) == ("监护人", "MUST_NOT", "安全监护", "作业中")
    r = extract_rule(unit("应归档保存记录。", ["安全管理", "安全培训"], ["发包单位应实施培训："]), ONTO)
    assert r["subject"] == "发包单位" and r["element"] == "安全培训" and r["phase"] == "日常管理"
    r = extract_rule(unit("应开展安全交底。"), ONTO, default_subject="工贸企业")
    assert r["subject"] == "工贸企业" and r["element"] == "安全交底"
    assert extract_rule(unit("工贸企业主要负责人应审批。"), ONTO)["subject"] == "工贸企业主要负责人"


@pytest.mark.parametrize(("text", "phase"), [("作业结束应验收。", "作业后"), ("进入前应检测。", "作业前"),
    ("作业期间应通风。", "作业中")])
def test_statute_phase(text, phase):
    assert extract_rule(unit(text), ONTO)["phase"] == phase


def test_thresholds_and_record_types():
    values = thresholds("至少2次，不超过30分钟，不小于2.5米，19.5%～23.5% VOL。")
    assert [(x["operator"], x["value"]) for x in values] == [(">=", 2), ("<=", 30), (">=", 2.5), (">=", 19.5), ("<=", 23.5)]
    assert all(x["status"] == "candidate" for x in values)
    r = extract_rule(unit("检测记录应归档保存，见附录 E。"), ONTO)
    assert r["record_types"] == ["气体检测记录表"]
    assert r["severity"] == "minor"


def answer(**kwargs):
    return {"subject": "作业单位", "modality": "MUST", "element": "安全培训", "summary": "应开展培训", "condition": "",
            "verify": "document", "severity": "major", **kwargs}


def test_confidence_is_explicit_and_alias_aware():
    a = answer(subject="监护人")
    b = answer(subject="监护人员")
    r = reconcile(a, b, b, ONTO)
    assert r == {"confidence": 1, "queue": "batch", "disagreements": []}
    r = reconcile(a, answer(element="作业审批"), answer(modality="MUST_NOT"), ONTO)
    assert r["confidence"] == 0.2 and r["queue"] == "review"
    assert {x["source"] for x in r["disagreements"]} == {"rule_vs_llm", "self_consistency"}


def test_fake_model_pipeline_and_review():
    fake = FakeClient(answer(), answer())
    rows = extract([Clause("X", "X", "作业单位应开展培训。", "clause")], ONTO, doc="DEMO", client=fake)
    assert rows[0]["queue"] == "batch" and rows[0]["status"] == "candidate"
    assert fake.messages[0] != fake.messages[1]
    more = [rows[0], {**rows[0], "id": "two", "queue": "review"}, {**rows[0], "id": "three"}, {**rows[0], "id": "four"}]
    final, stats = apply_review(more, {rows[0]["id"]: "accept", "two": {"action": "edit", "fields": {"severity": "minor"}}, "three": "reject"})
    assert len(final) == 2 and all(x["status"] == "confirmed" for x in final)
    assert (stats["accepted_unchanged"], stats["edited"], stats["rejected"], stats["pending"]) == (1, 1, 1, 1)
    assert stats["queues"] == {"batch": 3, "review": 1} and stats["changed_fields"] == {"severity": 1}
    assert rows[0]["status"] == "candidate"
    ops = to_change_set(rows)
    assert all(op["node"]["status"] == "candidate" for op in ops if op["op"] == "upsert_node")


def test_bad_model_remains_review():
    fake = FakeClient(answer(element="随便编造"), answer())
    rows = extract([Clause("X", "X", "单位应培训。", "clause")], ONTO, doc="DEMO", client=fake)
    assert rows[0]["errors"] and rows[0]["queue"] == "review" and rows[0]["llm"] == {}


def test_client_retry_cache_and_usage(tmp_path, monkeypatch):
    replies = iter(["{broken", '{"ok":true}'])
    sent = []
    def transport(req, timeout):
        sent.append(json.loads(req.data))
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": next(replies)}}],
                                    "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3}}).encode())
    monkeypatch.setattr("urllib.request.urlopen", transport)
    client = LLMClient(base_url="http://example.invalid/v1", model="fake", cache=tmp_path)
    messages = [{"role": "user", "content": "测试"}]
    assert client.chat_json(messages) == {"ok": True}
    assert "JSON 解析失败" in str(sent[1]["messages"])
    assert client.chat_json(messages) == {"ok": True}
    assert len(sent) == 2 and client.usage()["cache_hits"] == 2 and client.usage()["total_tokens"] == 6
    assert len(messages) == 1


def test_client_missing_config_and_json_failure(monkeypatch):
    monkeypatch.delenv("SHENRU_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("SHENRU_LLM_MODEL", raising=False)
    with pytest.raises(ValueError, match="未配置模型"):
        LLMClient().chat([])
    client = LLMClient()
    monkeypatch.setattr(client, "chat", lambda *a, **kw: "[]")
    with pytest.raises(ValueError, match="已重试一次"):
        client.chat_json([])


def test_embeddings_order(monkeypatch):
    client = LLMClient()
    monkeypatch.setattr(client, "_request", lambda *a: {"data": [{"index": 1, "embedding": [2.]}, {"index": 0, "embedding": [1.]}]})
    assert client.embed(["甲", "乙"]) == [[1.], [2.]]
    assert client.embed([]) == []
