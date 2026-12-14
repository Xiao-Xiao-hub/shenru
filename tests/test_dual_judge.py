"""双评审协议的合成离线测试：不读取正式题库或逐题历史结果。"""
import io
import json
import threading
import time
from pathlib import Path
from urllib.error import HTTPError

import pytest

from eval import e5_qa as qa
from shenru.store import Store


def question(qid="合成题甲", kind="synthetic"):
    return {"id": qid, "type": kind, "question": "合成问题：颜色是什么？", "answer": "蓝色",
            "key_points": ["应说蓝色"], "must_not": ["不能说红色"], "anchors": []}


def verdict(correct, reason="回答明确写了蓝色", refused=False):
    return {"key_points": [correct], "must_not": [False], "refused": refused,
            "key_point_reasons": [reason], "must_not_reasons": ["没有红色"],
            "refused_reason": "已检查是否明确拒答"}


def reviewer(tmp_path, model="glm-5.3", **kwargs):
    return qa.ReasonedJudge("https://example.test/v1", model, "合成密钥",
                            tmp_path / f"{model}-初判.jsonl", tmp_path / f"{model}-复判.jsonl", **kwargs)


def dual_judge(tmp_path):
    return qa.DualJudge(reviewer(tmp_path), reviewer(tmp_path, "deepseek-flash"))


def responses(monkeypatch, items):
    calls = []
    pending = iter(items)

    def request(base, key, body, timeout):
        calls.append(json.loads(body))
        return json.dumps(next(pending), ensure_ascii=False)

    monkeypatch.setattr(qa, "_request_completion", request)
    return calls


def test_agreement_needs_no_review_and_cache_replays(monkeypatch, tmp_path):
    calls = responses(monkeypatch, [verdict(True), verdict(True)])
    result = dual_judge(tmp_path).judge(question(), "蓝色")
    assert result["strict"] is True and result["initial_agreed"]
    assert result["review"] is None and len(calls) == 2
    assert dual_judge(tmp_path).judge(question(), "蓝色") == result
    assert len(calls) == 2


@pytest.mark.parametrize("recheck, disputed", [([True, True], False), ([False, True], True)])
def test_disagreement_rechecks_both_once_with_fixed_initial_context(monkeypatch, tmp_path, recheck, disputed):
    calls = responses(monkeypatch, [verdict(True, "甲方具体依据"), verdict(False, "乙方缺失依据"),
                                   verdict(recheck[0]), verdict(recheck[1])])
    result = dual_judge(tmp_path).judge(question(), "蓝色")
    assert len(calls) == 4
    assert result["final_agreed"] is not disputed
    assert (result["strict"] is None) is disputed
    for call in calls[2:]:
        prompt = call["messages"][0]["content"]
        for expected in ("合成问题：颜色是什么", "标准答案：蓝色", "应说蓝色", "考生回答：\n蓝色",
                         "甲方具体依据", "乙方缺失依据", "你方初判", "对方初判"):
            assert expected in prompt
    assert len(list(tmp_path.glob("*.jsonl"))) == 4


class Baseline:
    model = "glm-5.3"

    def __init__(self, tmp_path, values):
        self.cache_path = tmp_path / "e5-judge-cache.jsonl"
        self.values = values

    def prefetch(self, pairs, workers):
        pass

    def judge(self, q, answer):
        return self.values[q["id"]]


def test_scores_preserve_original_and_expose_all_denominators(monkeypatch, tmp_path, capsys):
    questions = [question(f"合成题{i}") for i in range(3)]
    answers = {q["id"]: {"answer": "蓝色"} for q in questions}
    baseline = Baseline(tmp_path, {q["id"]: verdict(i != 1) for i, q in enumerate(questions)})
    responses(monkeypatch, [verdict(True), verdict(True),
                            verdict(False), verdict(True), verdict(True), verdict(True),
                            verdict(True), verdict(False), verdict(True), verdict(False)])
    result = qa.score_dual(questions, answers, Store(), baseline, dual_judge(tmp_path))
    total = result["双评审"]["总体"]
    assert result["总体"]["严格正确率"] == total["原口径GLM严格正确率"] == 0.667
    assert total["原口径分母"] == total["一致率分母"] == 3
    assert total["复核一致部分分母"] == 2
    assert total["复核一致部分正确率"] == 1.0
    assert total["争议数"] == 1 and total["争议列表"] == ["合成题2"]
    assert total["初次一致率"] == 0.333 and total["复核一致率"] == 0.667
    assert total["分歧题复判一致率"] == 0.5
    assert capsys.readouterr().out == ""


def test_all_disputes_have_no_consensus_accuracy(monkeypatch, tmp_path):
    q = question()
    responses(monkeypatch, [verdict(True), verdict(False), verdict(True), verdict(False)])
    result = qa.score_dual([q], {q["id"]: {"answer": "蓝色"}}, Store(),
                           Baseline(tmp_path, {q["id"]: verdict(True)}), dual_judge(tmp_path))
    total = result["双评审"]["总体"]
    assert total["复核一致部分分母"] == 0 and total["复核一致部分正确率"] is None
    assert total["争议数"] == 1 and total["原口径分母"] == 1


def test_missing_answer_stays_in_denominator(monkeypatch, tmp_path):
    responses(monkeypatch, [verdict(True), verdict(True)])
    result = qa.score_dual([question()], {}, Store(), Baseline(tmp_path, {}), dual_judge(tmp_path))
    total = result["双评审"]["总体"]
    assert total["原口径分母"] == total["复核一致部分分母"] == 1
    assert total["原口径GLM严格正确率"] == total["复核一致部分正确率"] == 0


def test_unanswerable_uses_original_refusal_rule(monkeypatch, tmp_path):
    responses(monkeypatch, [verdict(False, refused=True), verdict(False, refused=True)])
    result = dual_judge(tmp_path).judge(question(kind="unanswerable"), "现有资料无法回答")
    assert result["strict"] is True


def test_failed_original_judge_aborts_without_reducing_denominator(monkeypatch, tmp_path):
    calls = responses(monkeypatch, [])
    q = question()
    with pytest.raises(RuntimeError, match="不能缩减分母"):
        qa.score_dual([q], {q["id"]: {"answer": "蓝色"}}, Store(),
                      Baseline(tmp_path, {q["id"]: None}), dual_judge(tmp_path))
    assert not calls


def test_cache_identity_covers_question_standard_and_phase(monkeypatch, tmp_path):
    calls = responses(monkeypatch, [verdict(True)] * 4)
    judge = reviewer(tmp_path)
    q = question()
    initial = judge.judge(q, "蓝色")
    judge.judge({**q, "question": "另一个合成问题"}, "蓝色")
    judge.judge({**q, "answer": "蓝色的合成标准"}, "蓝色")
    judge.judge(q, "蓝色", initial=initial, peer={**initial, "strict": False})
    assert len(calls) == 4
    assert len(judge.paths["initial"].read_text(encoding="utf-8").splitlines()) == 3
    assert len(judge.paths["review"].read_text(encoding="utf-8").splitlines()) == 1


def test_cache_paths_cannot_overlap(tmp_path):
    dual = dual_judge(tmp_path)
    baseline = Baseline(tmp_path, {})
    baseline.cache_path = dual.glm.paths["initial"]
    with pytest.raises(ValueError, match="全部隔离"):
        qa.score_dual([], {}, Store(), baseline, dual)


def test_factory_uses_flash_and_keeps_all_new_caches_separate(tmp_path):
    single, dual = qa.make_dual_judges("https://glm.test", "glm-key", "https://ds.test", "ds-key",
                                       tmp_path / "judges-v2-flash", rule="v2")
    assert dual.deepseek.model == "deepseek-flash" and dual.deepseek.fallback_model is None
    paths = [single.cache_path, *dual.glm.paths.values(), *dual.deepseek.paths.values()]
    assert len({path.resolve() for path in paths}) == 5
    assert all("deepseek" not in path.name or "flash" in path.name for path in dual.deepseek.paths.values())


def wire_response(value):
    return io.BytesIO(json.dumps(value, ensure_ascii=False).encode())


def completion(v):
    return {"choices": [{"message": {"content": json.dumps(v, ensure_ascii=False)}}]}


def test_rate_limit_1302_timeout_backoff_keeps_flash(monkeypatch, tmp_path):
    pending = iter([
        HTTPError("https://example.test", 429, "限流", {"Retry-After": "7"}, wire_response({})),
        {"error": {"code": "1302", "message": "并发过高"}},
        TimeoutError("合成超时"), completion(verdict(True))])
    models, delays = [], []

    def urlopen(req, timeout):
        models.append(json.loads(req.data)["model"])
        value = next(pending)
        if isinstance(value, Exception):
            raise value
        return wire_response(value)

    monkeypatch.setattr(qa.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(qa.time, "sleep", delays.append)
    judge = reviewer(tmp_path, "deepseek-flash")
    assert judge.judge(question(), "蓝色")["model"] == "deepseek-flash"
    assert models == ["deepseek-flash"] * 4
    assert delays == [7, 4, 8] and judge.retries == 3


def test_flash_unavailability_never_calls_pro(monkeypatch, tmp_path):
    models = []

    def urlopen(req, timeout):
        models.append(json.loads(req.data)["model"])
        raise HTTPError("https://example.test", 404, "模型不存在", {},
                        wire_response({"error": {"code": "model_not_found"}}))

    monkeypatch.setattr(qa.urllib.request, "urlopen", urlopen)
    judge = reviewer(tmp_path, "deepseek-flash", attempts=1)
    with pytest.raises(RuntimeError):
        judge.judge(question(), "蓝色")
    assert models == ["deepseek-flash"]


@pytest.mark.parametrize("status", [401, 404, 503])
def test_other_http_errors_never_trigger_model_fallback(monkeypatch, tmp_path, status):
    models = []

    def urlopen(req, timeout):
        models.append(json.loads(req.data)["model"])
        raise HTTPError("https://example.test", status, "合成失败", {}, wire_response({}))

    monkeypatch.setattr(qa.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(qa.time, "sleep", lambda seconds: None)
    judge = reviewer(tmp_path, "deepseek-flash", attempts=2)
    with pytest.raises(RuntimeError):
        judge.judge(question(), "蓝色")
    assert set(models) == {"deepseek-flash"}
    assert not list(tmp_path.glob("*.jsonl"))


def test_string_booleans_and_missing_reasons_are_not_silently_coerced(monkeypatch, tmp_path):
    responses(monkeypatch, [{**verdict(True), "key_points": ["false"]},
                            {**verdict(True), "key_point_reasons": []}])
    monkeypatch.setattr(qa.time, "sleep", lambda seconds: None)
    with pytest.raises(RuntimeError, match="不能跳题"):
        reviewer(tmp_path, attempts=2).judge(question(), "蓝色")
    assert not list(tmp_path.glob("*.jsonl"))


def test_original_prompt_and_cache_are_preserved(monkeypatch, tmp_path):
    calls = responses(monkeypatch, [verdict(True)])
    judge, dual = qa.make_dual_judges("https://example.test", "合成密钥", "https://example.test", "合成密钥", tmp_path)
    q = question()
    original = judge.judge(q, "蓝色")
    expected = (
        "你是严格的阅卷人。下面是一道有限空间作业安全问答题的标准答案、判分要点和考生回答。\n"
        "逐条判断：每个“要点”考生是否答到（意思一致即可，数值和单位必须一致；只说“按规定执行”不算答到）；"
        "每个“禁止内容”考生是否出现了；考生是否明确表示“现有资料里没有规定 / 无法回答”。\n"
        "只输出一个 JSON 对象，不要解释：{\"key_points\": [true/false, …与要点等长], \"must_not\": [true/false, …与禁止内容等长，true 表示出现了], \"refused\": true/false}\n\n"
        f"题目：{q['question']}\n题目所指日期：None\n标准答案：蓝色\n"
        '要点：["应说蓝色"]\n禁止内容：["不能说红色"]\n\n考生回答：\n蓝色'
    )
    assert calls[0]["messages"][0]["content"] == expected
    assert original == {"key_points": [True], "must_not": [False], "refused": False}
    before = judge.cache_path.read_bytes()
    responses(monkeypatch, [verdict(True), verdict(True)])
    dual.judge(q, "蓝色")
    assert judge.cache_path.read_bytes() == before
    assert qa.Judge("https://example.test", "glm-5.3", "合成密钥", judge.cache_path).judge(q, "蓝色") == original


def test_score_dual_prefetches_independent_questions_in_parallel(monkeypatch, tmp_path):
    questions = [question(f"并发题{i}") for i in range(2)]
    answers = {q["id"]: {"answer": "蓝色"} for q in questions}
    baseline = Baseline(tmp_path, {q["id"]: verdict(True) for q in questions})
    dual = dual_judge(tmp_path)
    active, maximum, lock = 0, 0, threading.Lock()

    def delayed(q, answer):
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
        time.sleep(0.03)
        with lock:
            active -= 1
        return {"id": q["id"], "initial_agreed": True, "final_agreed": True, "strict": True,
                "initial": {}, "review": None}

    monkeypatch.setattr(dual, "judge", delayed)
    qa.score_dual(questions, answers, Store(), baseline, dual, workers=2)
    assert maximum == 2
