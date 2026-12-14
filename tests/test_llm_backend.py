"""通过实际 HTTP 边界检查对话请求。旧请求样本来自切换前的 619f12e。"""
import io
import json
import os
import sys
import urllib.request

import httpx
import pytest

from eval import e5_run
from ops.nexent.setup import Nexent
from shenru.llm.client import LLMClient

MESSAGES = [{"role": "user", "content": "条款"}]
OFF = {"chat_template_kwargs": {"enable_thinking": False}}
CASES = [(None, {"reasoning_effort": "none"}), ("ollama", {"reasoning_effort": "none"}),
         ("vllm", OFF), ("mindie", OFF), ("maas", {"chat_template_kwargs": {"thinking": False}})]


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch):
    for name in os.environ.copy():
        if name.startswith("SHENRU_"):
            monkeypatch.delenv(name)


def capture(calls, replies):
    def urlopen(request, timeout):
        calls.append(request.data)
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": next(replies)}}]}).encode())
    return urlopen


def select(monkeypatch, backend):
    if backend is None:
        monkeypatch.delenv("SHENRU_LLM_BACKEND", raising=False)
    else:
        monkeypatch.setenv("SHENRU_LLM_BACKEND", backend)


@pytest.mark.parametrize("backend,options", CASES)
def test_chat_http_body(monkeypatch, backend, options):
    select(monkeypatch, backend)
    monkeypatch.setenv("SHENRU_LLM_REASONING_EFFORT", "none")
    calls = []
    monkeypatch.setattr(urllib.request, "urlopen", capture(calls, iter(["{}"])))
    client = LLMClient(base_url="http://example.invalid/v1", model="测试", cache="", extra_body={"seed": 1})
    client.chat(MESSAGES, json_schema={"type": "object"})
    expected = {"model": "测试", "messages": MESSAGES, "temperature": 0, "max_tokens": 512, "seed": 1,
                **options, "response_format": {"type": "json_schema", "json_schema": {
                    "name": "result", "strict": True, "schema": {"type": "object"}}}}
    assert calls == [json.dumps(expected).encode()]


@pytest.mark.parametrize("backend,expected", [(None, {}), ("ollama", {}), ("maas", {}), ("mindie", {}), ("vllm", OFF)])
def test_unspecified_effort(monkeypatch, backend, expected):
    select(monkeypatch, backend)
    monkeypatch.delenv("SHENRU_LLM_REASONING_EFFORT", raising=False)
    calls = []
    monkeypatch.setattr(urllib.request, "urlopen", capture(calls, iter(["正文"])))
    LLMClient(base_url="http://example.invalid/v1", model="测试", cache="").chat(MESSAGES)
    assert calls == [json.dumps({"model": "测试", "messages": MESSAGES, "temperature": 0,
                                 "max_tokens": 512, **expected}).encode()]


@pytest.mark.parametrize("effort", ["low", "medium", "high"])
def test_vllm_boolean_template_preserves_other_keys(monkeypatch, effort):
    select(monkeypatch, "vllm")
    extra = {"chat_template_kwargs": {"language": "zh"}, "reasoning_effort": "none"}
    calls = []
    monkeypatch.setattr(urllib.request, "urlopen", capture(calls, iter(["正文"])))
    LLMClient(base_url="http://example.invalid/v1", model="测试", cache="", reasoning_effort=effort,
              extra_body=extra).chat(MESSAGES)
    body = json.loads(calls[0])
    assert body["chat_template_kwargs"] == {"language": "zh", "enable_thinking": True}
    assert "reasoning_effort" not in body
    assert extra == {"chat_template_kwargs": {"language": "zh"}, "reasoning_effort": "none"}


def test_unknown_backend_and_effort(monkeypatch):
    select(monkeypatch, "vlmm")
    with pytest.raises(ValueError, match="SHENRU_LLM_BACKEND 'vlmm'.*ollama, vllm, mindie, maas"):
        LLMClient()
    select(monkeypatch, "vllm")
    with pytest.raises(ValueError, match="none、low、medium 或 high"):
        LLMClient(reasoning_effort="typo").chat(MESSAGES)


@pytest.mark.parametrize("backend,options", CASES)
def test_eval_cli_planning_and_answer_http(monkeypatch, tmp_path, backend, options):
    select(monkeypatch, backend)
    gold = tmp_path / "input.jsonl"
    gold.write_text('{"id":"X","question":"测试"}\n', encoding="utf-8")
    argv = ["e5_run", "--mode", "pack", "--plan", "--name", "test", "--model", "测试",
            "--base", "http://example.invalid/v1", "--gold", str(gold), "--out-dir", str(tmp_path),
            "--max-tokens", "4096", "--reasoning-effort", "none"]
    if backend == "vllm":  # 显式参数优先于环境
        select(monkeypatch, "ollama")
        argv.extend(["--backend", "vllm"])
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setattr(e5_run, "build", lambda *args: None)
    monkeypatch.setattr(e5_run.Runner, "call_tool", lambda *args: "{}")
    calls = []
    monkeypatch.setattr(e5_run, "urlopen", capture(calls, iter(['["条款"]', "", "正文"])))
    e5_run.main()
    plan, first, last = map(json.loads, calls)
    user = {"role": "user", "content": "测试"}
    common = {"model": "测试", "temperature": 0, **options, "max_tokens": 4096}
    assert plan == {**common, "messages": [{"role": "system", "content": e5_run.PLAN_SYS}, user]}
    assert first == {**common, "messages": [{"role": "system", "content": e5_run.PACK_SYS}, user],
                     "tools": [{"type": "function", "function": t} for t in [e5_run.PACK_TOOL, e5_run.TOOLS[1]]]}
    assert last == {**first, "messages": [*first["messages"], {"role": "assistant", "content": "", "tool_calls": [
        {"id": "plan_lookup", "type": "function", "function": {"name": "regulation_lookup", "arguments":
         json.dumps({"question": "测试", "queries": ["条款"]}, ensure_ascii=False)}}]},
        {"role": "tool", "tool_call_id": "plan_lookup", "content": "{}"}]}
    meta = json.loads((tmp_path / "e5-answers-test.meta.json").read_text())
    assert meta["backend"] == (backend or "ollama")
    assert meta["max_tokens"] == 4096 and all(meta[k] == v for k, v in options.items())
    assert e5_run.EXTRA_BODY == {}


@pytest.mark.parametrize("backend,options", CASES)
def test_nexent_registration(monkeypatch, tmp_path, backend, options):
    select(monkeypatch, backend)
    env = tmp_path / "nexent.env"
    env.write_text("SHENRU_LLM_MODEL=model\nSHENRU_LLM_BASE_URL=http://service.invalid/v1\n"
                   "SHENRU_REASONING_EFFORT=none\nSHENRU_NEXENT_MODEL=alias\n")
    nexent = Nexent(env)
    models, probes, saved = [], [], []
    local = backend in (None, "ollama")

    def handle(req):
        path = req.url.path
        body = json.loads(req.content) if req.content else None
        if path == "/model/list":
            response = {"data": models}
        elif path == "/model/temporary_healthcheck":
            probes.append(body)
            response = {"data": {"connectivity": True}}
        elif path == "/model/create":
            models.append({**body, "model_id": len(models) + 1})
            response = {}
        elif path == "/config/load_config":
            response = {"config": {"models": {"embedding": {"name": "原向量模型", "id": 42}},
                                   "app": {"icon": {"type": "", "iconKey": ""}}}}
        elif path == "/config/save_config":
            saved.append(body)
            response = {}
        elif local and path == "/api/tags":
            response = {"models": [{"name": "model"}, {"name": "alias"}]}
        elif local and path == "/api/show":
            response = {"parameters": "num_ctx 24576\nnum_thread 4"}
        elif local and path == "/api/ps":
            response = {}
        else:
            pytest.fail(f"非预期请求 {path}")
        return httpx.Response(200, json=response)

    nexent.client.close()
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        nexent.client = client
        nexent.models()
    assert probes[0] == {"model_factory": "OpenAI-API-Compatible", "base_url": "http://service.invalid/v1",
                         "api_key": "ollama", "timeout_seconds": 900, "concurrency_limit": 1,
                         "model_type": "llm", "model_name": "alias" if local else "model",
                         "display_name": "慎入本地对话" if local else f"慎入 {backend} 对话",
                         "context_window_tokens": 24576, "max_input_tokens": 20480, "max_output_tokens": 4096,
                         "default_output_reserve_tokens": 4096, "temperature": 0, "extra_params": {"__custom__": options}}
    assert [model["model_type"] for model in models] == (["llm", "embedding"] if local else ["llm"])
    if not local:
        assert saved[0]["models"]["embedding"] == {"modelName": "原向量模型", "id": 42}


def test_nexent_agent_uses_registered_vllm_model_and_template(monkeypatch, tmp_path):
    select(monkeypatch, "vllm")
    nexent = Nexent(tmp_path / "nexent.env")
    nexent.env["SHENRU_AGENT_TOOLS"] = "cite"
    monkeypatch.setattr("ops.nexent.setup.write_json", lambda *args: None)
    registered = [{"model_id": 1, "display_name": "慎入本地对话"},
                  {"model_id": 2, "display_name": "慎入 vllm 对话"}]
    payloads = []

    def request(method, route, **kwargs):
        if route == "/agent/update":
            payloads.append(kwargs["json"])
            return {"agent_id": 5}
        if route == "/agent/search_info":
            return payloads[-1]
        return {
            "/memory/config/load": {"MEMORY_SWITCH": "N"}, "/model/list": {"data": registered},
            "/skills": {"skills": []}, "/indices": {"indices_info": [{"display_name": "有限空间法规与指导材料",
                                                                    "name": "index"}]},
            "/tool/list": [{"usage": "shenru-kg", "name": "cite", "tool_id": 1}],
            "/agent/list": [{"name": "shenru", "agent_id": 5, "current_version_no": 1}],
        }[route]

    monkeypatch.setattr(nexent, "request", request)
    with nexent.client:
        nexent.agent()
    assert payloads[0]["model_ids"] == [2]
    assert payloads[0]["model_params_override"] == {"2": {"temperature": 0, "extra_params": {"__custom__": OFF}}}


def test_frozen_ollama_low_request_with_both_backend_settings(monkeypatch):
    # 原客户端的原始 HTTP 字节。覆盖冻结本地基线使用的 low 和单次输出上限。
    original = (b'{"model": "qwen", "messages": [{"role": "user", "content": "test"}], '
                b'"temperature": 0, "max_tokens": 4096, "reasoning_effort": "low"}')
    bodies = []
    monkeypatch.setattr(urllib.request, "urlopen", capture(bodies, iter(["ok", "ok"])))
    for backend in (None, "ollama"):
        select(monkeypatch, backend)
        client = LLMClient(base_url="http://example.invalid", model="qwen", reasoning_effort="low")
        client.chat([{"role": "user", "content": "test"}], max_tokens=4096)
    assert bodies == [original, original]


def test_e6_loopback_and_reference_model_use_separate_backends(monkeypatch):
    from eval.e6_extract import ollama_root, reference_client

    select(monkeypatch, "vllm")
    assert ollama_root(LLMClient(base_url="http://127.0.0.1:18457/v1")) is None
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test")
    calls = []
    monkeypatch.setattr(urllib.request, "urlopen", capture(calls, iter(["正文"])))
    reference_client().chat(MESSAGES)
    assert "chat_template_kwargs" not in json.loads(calls[0])
    assert json.loads(calls[0])["thinking"] == {"type": "disabled"}
