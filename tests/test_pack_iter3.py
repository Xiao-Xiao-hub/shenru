"""第三轮结构补全、回退和数据隔离的合成检查。"""
from pathlib import Path
import pytest

from eval import pack_iter3
from shenru.api import Service
from shenru.pack import Pack, RULES, DEFAULT_DISABLED
from shenru.pack_semantic import rerank_norms, structural_sentence


def test_split_does_not_parse_other_partition(monkeypatch, tmp_path):
    root = tmp_path / "data/eval"
    root.mkdir(parents=True)
    (root / "e5_qa.jsonl").write_text('{"id":"a"}\n不可解析报告行\n不可解析报告行\n', encoding="utf-8")
    (root / "e5_qa_dev2.jsonl").write_text('\n'.join(['{"id":"a"}']*60 + ['不可解析内部题']*60), encoding="utf-8")
    monkeypatch.setattr(pack_iter3, "ROOT", tmp_path)
    assert len(list(pack_iter3.questions("old40"))) == 1
    assert len(list(pack_iter3.questions("tune"))) == 60
    with pytest.raises(ValueError):
        list(pack_iter3.questions("heldout"))


def test_missing_or_failed_reranker_preserves_lookup(kg, monkeypatch):
    monkeypatch.delenv("SHENRU_RERANK", raising=False)
    svc = Service(kg)
    svc.today = "2026-11-17"
    question = "气体检测应当满足什么条件？"
    expected = svc.regulation_lookup(question)
    class Broken:
        def scores(self, *args):
            raise RuntimeError("模型不可用")
    svc.reranker = Broken()
    assert svc.regulation_lookup(question) == expected
    assert svc.kg_search(question) == Service(kg).kg_search(question)


def test_structural_parent_and_children_keep_exact_text(kg):
    pack = Pack(Service(kg))
    parent = "GB46768-2025#5.9.1"
    child = "GB46768-2025#5.9.1.a"
    text = structural_sentence(pack, parent)
    assert kg.get_node(child).props["text"].rstrip("。") in text
    text = structural_sentence(pack, child)
    assert kg.get_node(parent).props["text"].split("\n")[0] in text
    assert child in text


def test_rerank_candidates_unique_and_bounded(kg):
    svc = Service(kg)
    seen = []
    class Fake:
        def scores(self, question, documents):
            seen.extend(documents)
            return [.9-i*.01 for i in range(len(documents))]
    svc.reranker = Fake()
    pack = Pack(svc)
    ranked = svc._rank("气体检测", "2026-11-17", None)
    result = rerank_norms(pack, "气体检测", ranked, {"depth": 12, "diversity": True})
    assert len(result) == len(seen) <= 12
    assert len({pack._anchor(n) for _, n in result}) == len(result)


def test_rule_switches_are_instance_local(kg):
    svc = Service(kg)
    svc.pack_disabled_rules = set(RULES)
    pack = Pack(svc)
    assert pack._expand("下井") == "下井"
    assert not pack._aspects("气体检测和通风")
    fresh = Pack(Service(kg))
    assert fresh.enabled("children")
    assert DEFAULT_DISABLED == {"definitions", "forms"}
    assert not fresh.enabled("definitions") and not fresh.enabled("forms")


def test_semantic_lookup_uses_scores_and_complete_structure(kg):
    svc = Service(kg)
    svc.today = "2026-11-17"
    svc._reranker_attempted = True
    class Fake:
        def scores(self, question, documents):
            return [.8] * len(documents)
    svc.reranker = Fake()
    svc.pack_semantic = {"depth": 30, "threshold": .2, "structure": True, "diversity": True, "cases": False}
    result = svc.regulation_lookup("气体检测条件")
    assert result["作答要点"]["必须写"]
    assert "分别检索的方面" not in result
    assert "相关但未展开的条款编号" in result
    assert len(__import__('json').dumps(result, ensure_ascii=False)) <= 8500


def test_alias_switch_also_reaches_aspect_detector(kg, monkeypatch):
    seen = []
    def detector(question, *, expand_aliases=True):
        seen.append(expand_aliases)
        return []
    monkeypatch.setattr("shenru.pack.split_aspects", detector)
    svc = Service(kg)
    svc.pack_disabled_rules = {"aliases"}
    Pack(svc)._aspects("任意提问")
    svc.pack_disabled_rules = set()
    Pack(svc)._aspects("任意提问")
    assert seen == [False, True]


def test_online_rate_failure_reduces_following_requests_to_one(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    import threading
    import time
    import urllib.request
    from eval import e5_run, e5_qa
    from eval.pack_iter3_online import install_limits
    active, peak, fail = 0, 0, True
    lock = threading.Lock()
    @contextmanager
    def fake_open(request, **kwargs):
        nonlocal active, peak, fail
        if fail:
            fail = False
            raise TimeoutError("临时故障")
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            time.sleep(.01)
            yield object()
        finally:
            with lock:
                active -= 1
    monkeypatch.setattr(e5_run, "urlopen", fake_open)
    monkeypatch.setattr(e5_qa, "_request_completion", e5_qa._request_completion)
    gates = install_limits(2)
    def call(_):
        with e5_run.urlopen(urllib.request.Request("https://api.deepseek.com/v1/chat/completions")):
            pass
    with pytest.raises(TimeoutError):
        call(0)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(call, range(4)))
    assert gates["deepseek"].limit == 1 and peak == 1
