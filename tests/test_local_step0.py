"""本地模型第 0 步的 HTTP 请求与空正文重答边界。"""
import io
import json
import sys

from eval import e5_run


def _response(content, *, reasoning=None, completion_tokens=None):
    message = {"content": content}
    if reasoning is not None:
        message["reasoning_content"] = reasoning
    result = {"choices": [{"message": message}]}
    if completion_tokens is not None:
        result["usage"] = {"completion_tokens": completion_tokens}
    return io.BytesIO(json.dumps(result).encode())


def _run(monkeypatch, tmp_path, replies, *options):
    gold = tmp_path / "input.jsonl"
    gold.write_text('{"id":"X","question":"测试问题"}\n', encoding="utf-8")
    bodies = []

    def urlopen(request, timeout):
        bodies.append(json.loads(request.data))
        return next(replies)

    monkeypatch.setattr(e5_run, "urlopen", urlopen)
    monkeypatch.setattr(e5_run, "build", lambda *args: None)
    monkeypatch.setattr(sys, "argv", [
        "e5_run", "--mode", "pack", "--name", "step0", "--model", "测试模型",
        "--base", "http://example.invalid/v1", "--gold", str(gold), "--out-dir", str(tmp_path),
        "--max-tokens", "8", "--reasoning-effort", "low", *options,
    ])
    e5_run.main()
    record = json.loads((tmp_path / "e5-answers-step0.jsonl").read_text(encoding="utf-8"))
    return bodies, record


def test_plan_structured_request_and_empty_retry_once(monkeypatch, tmp_path):
    """规划独立约束且关思考；耗尽后对原消息只补发一次关思考请求。"""
    replies = iter([
        _response('["适用范围"]'),
        _response("先查依据"),
        _response("", reasoning="思考已耗尽", completion_tokens=8),
        _response("重答正文", completion_tokens=1),
    ])
    bodies, record = _run(monkeypatch, tmp_path, replies, "--plan", "--plan-structured", "--empty-retry")

    assert len(bodies) == 4
    plan, lookup, first_answer, retry = bodies
    assert plan["messages"][0]["content"] == e5_run.PLAN_SYS
    assert plan["reasoning_effort"] == "none"
    schema = plan["response_format"]["json_schema"]["schema"]
    assert schema["type"] == "array"
    assert schema["minItems"] == 1 and schema["maxItems"] == 4
    assert schema["items"]["type"] == "string"
    assert lookup["reasoning_effort"] == "low"
    assert first_answer["reasoning_effort"] == "low"
    assert retry["reasoning_effort"] == "none"
    assert retry["messages"] == first_answer["messages"]
    assert record["answer"] == "重答正文"
    assert record["plan_parseable"] is True
    assert record["empty_retry_count"] == 1


def test_empty_answer_without_exhaustion_does_not_retry(monkeypatch, tmp_path):
    """正文空但输出额度未耗尽时，不能把同一消息再发一次。"""
    replies = iter([_response("", reasoning="仍有额度", completion_tokens=7)])
    bodies, record = _run(monkeypatch, tmp_path, replies, "--empty-retry")

    assert len(bodies) == 1
    assert record["answer"] == ""
    assert record["empty_retry_count"] == 0


def test_retry_itself_exhausted(monkeypatch, tmp_path):
    empty = lambda: _response("", reasoning="额度耗尽", completion_tokens=8)
    bodies, record = _run(monkeypatch, tmp_path, iter([empty(), empty()]), "--empty-retry")
    assert len(bodies) == 2
    assert record["answer"] == ""
    assert record["empty_retry_count"] == 1
