import argparse
import json
from pathlib import Path

from eval import e5_pack, e5_run


def test_pack_self_check_uses_tool_results_and_records_usage(monkeypatch):
    runner = e5_run.Runner.__new__(e5_run.Runner)
    runner.a = argparse.Namespace(mode="pack", max_steps=2, base="local", model="fake", self_check=True)
    runner.key, runner.system, runner.tools = None, "system", []
    runner.call_tool = lambda name, args: json.dumps({"作答要点": {"必须写": ["依据句"], "可以补充": []}}, ensure_ascii=False)
    requests = []
    responses = [
        {"tool_calls": [{"id": "c", "function": {"name": "regulation_lookup", "arguments": "{}"}}], "_usage": {"total_tokens": 10}},
        {"content": "初稿", "_usage": {"total_tokens": 20}},
        {"content": "修正后", "_usage": {"total_tokens": 30}},
    ]
    def fake_chat(base, model, key, messages, tools=None):
        requests.append((messages[:], tools))
        return responses.pop(0)
    monkeypatch.setattr(e5_run, "chat", fake_chat)
    result = runner.answer({"id": "test", "question": "问题"})
    assert result["answer"] == "修正后"
    assert result["tool_results"][0]["tool"] == "regulation_lookup"
    assert result["self_check"]["answer_usage"] == [{"total_tokens": 10}, {"total_tokens": 20}]
    assert result["self_check"]["check_usage"] == [{"total_tokens": 30}]
    assert result["self_check"]["answer_seconds"] >= 0
    assert result["self_check"]["check_seconds"] >= 0
    assert requests[-1][1] is None
    context = json.loads(requests[-1][0][1]["content"])
    assert context["初稿"] == "初稿" and context["作答要点"][0]["必须写"] == ["依据句"]


def test_checklist_metrics_are_anchor_level_and_keep_existing_coverage(monkeypatch, tmp_path):
    (tmp_path / "data/eval").mkdir(parents=True)
    (tmp_path / "eval/results").mkdir(parents=True)
    questions = [
        {"id": "dev", "question": "q1", "type": "rule", "anchors": ["DOC-2023#A1.P1", "DOC-2023#A2"]},
        {"id": "report", "question": "q2", "type": "rule", "anchors": ["DOC-2023#A3"]},
    ]
    (tmp_path / "data/eval/e5_qa.jsonl").write_text("\n".join(map(json.dumps, questions)), encoding="utf-8")
    class FakeService:
        def __init__(self, store): pass
        def regulation_lookup(self, question, date, industry):
            if question == "q1":
                return {"依据": ["DOC-2023#A1", "DOC-2023#A2"], "作答要点": {"必须写": ["《规定》第一条【DOC-2023#A1.P1】。"]}}
            return {"依据": ["DOC-2023#A3"], "作答要点": {"必须写": []}}
        def kg_search(self, question, date): return {}
    monkeypatch.setattr(e5_pack, "ROOT", tmp_path)
    monkeypatch.setattr(e5_pack, "Store", lambda: object())
    monkeypatch.setattr(e5_pack, "build", lambda *args: None)
    monkeypatch.setattr(e5_pack, "Service", FakeService)
    monkeypatch.setattr("sys.argv", ["e5_pack"])
    e5_pack.main()
    out = json.loads((tmp_path / "eval/results/e5-pack.json").read_text(encoding="utf-8"))
    assert out["依据包"]["全部"]["全部命中"] == 1
    assert out["必须写清单"]["开发"]["标准锚点覆盖率"] == 0.5
    assert out["必须写清单"]["报告"]["标准锚点覆盖率"] == 0
    assert out["必须写清单"]["全部"]["平均条数"] == 0.5


def test_anchors_in_brackets_and_cases():
    assert e5_pack.anchors_in(["《规定》【DOC-2023#A1.P1】", "案例【PC.P0001】"]) == {"DOC-2023#A1", "P0001"}


def test_self_check_skips_missing_checklist(monkeypatch):
    runner = e5_run.Runner.__new__(e5_run.Runner)
    runner.a = argparse.Namespace(mode="pack", max_steps=1, base="local", model="fake", self_check=True)
    runner.key, runner.system, runner.tools = None, "system", []
    monkeypatch.setattr(e5_run, "chat", lambda *args: {"content": "初稿"})
    result = runner.answer({"id": "test", "question": "问题"})
    assert result["answer"] == "初稿"
    assert result["self_check"]["skipped"] == "工具返回中没有有效作答要点"
    assert result["self_check"]["check_usage"] == []


def test_custom_gold_all_dev_parses_every_row_and_preserves_metrics(monkeypatch, tmp_path):
    gold = tmp_path / "dev.jsonl"
    gold.write_text('\n'.join(json.dumps({"id": f"x{i}", "question": "q", "type": "rule",
                                        "anchors": ["DOC#A1"]}) for i in range(4)), encoding="utf-8")
    out = tmp_path / "out.json"
    class FakeService:
        def __init__(self, store): pass
        def regulation_lookup(self, *args):
            return {"作答要点": {"必须写": ["原文【DOC#A1】"]}}
        def kg_search(self, *args): return {}
    monkeypatch.setattr(e5_pack, "Store", lambda: object())
    monkeypatch.setattr(e5_pack, "build", lambda *args: None)
    monkeypatch.setattr(e5_pack, "Service", FakeService)
    monkeypatch.setattr("sys.argv", ["e5_pack", "--gold", str(gold), "--all-dev", "--dev-only", "--out", str(out)])
    e5_pack.main()
    metrics = json.loads(out.read_text(encoding="utf-8"))
    assert metrics["依据包"]["开发"] == {"n": 4, "至少命中一条": 1.0, "全部命中": 1.0}
    assert "报告" not in metrics["依据包"]
    assert metrics["必须写清单"]["开发"]["标准锚点覆盖率"] == 1.0


def test_dev_only_does_not_parse_report_rows(monkeypatch, tmp_path):
    gold = tmp_path / "mixed.jsonl"
    gold.write_text(json.dumps({"id": "dev", "question": "q", "type": "rule", "anchors": []}) +
                    '\n报告内容不得解析\n报告内容不得解析\n', encoding="utf-8")
    class FakeService:
        def __init__(self, store): pass
        def regulation_lookup(self, *args): return {}
        def kg_search(self, *args): return {}
    monkeypatch.setattr(e5_pack, "Store", lambda: object())
    monkeypatch.setattr(e5_pack, "build", lambda *args: None)
    monkeypatch.setattr(e5_pack, "Service", FakeService)
    monkeypatch.setattr("sys.argv", ["e5_pack", "--gold", str(gold), "--dev-only", "--out", str(tmp_path / "out.json")])
    e5_pack.main()
    assert len(json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))["逐题"]) == 1
