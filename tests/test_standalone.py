"""单机版只连接内存里的模型桩，不依赖 Ollama 或模型缓存。"""
import ast
import json
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from shenru.api import Service
from shenru.app import create_app
from shenru.llm.agent import MODEL, TOOLS
from shenru.store import Store

ROOT = Path(__file__).resolve().parents[1]


def stream(*deltas):
    lines = ["data: " + json.dumps({"choices": [{"delta": d}]}) for d in deltas]
    return httpx.Response(200, text="\n\n".join([*lines, "data: [DONE]", ""]))


def call(name, arguments):
    return {"tool_calls": [{"index": 0, "id": "test", "function": {"name": name, "arguments": arguments}}]}


def events(response):
    assert response.headers["content-type"].startswith("text/event-stream")
    return [json.loads(row[5:]) for row in response.text.splitlines() if row.startswith("data:")]


def test_prompt_tools_history_stream_and_links(kg, tmp_path):
    setup = ast.parse((ROOT / "ops/nexent/setup.py").read_text("utf8"))
    expected = next(ast.literal_eval(n.value) for n in setup.body if isinstance(n, ast.Assign)
                    and getattr(n.targets[0], "id", "") == "AGENT_TOOLS")
    assert list(TOOLS) == expected
    history = [{"role": "user", "content": "监护人"}, {"role": "assistant", "content": "全程监护。"}]
    requests = []

    def model(request):
        assert request.url.path == "/v1/chat/completions"
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return stream(call("cite", '{"anchor_id":"GB46768-'), call("", '2025#6.3.1"}'))
        return stream({"content": "**有依据**"}, {"content": "\n<script>alert(1)</script> ![图](https://example.org/a)"})

    with TestClient(create_app(Service(kg, materials_root=str(tmp_path)), transport=httpx.MockTransport(model))) as client:
        assert "有限空间作业问答" in client.get("/").text
        assert "开始核查" in client.get("/jobs").text
        assert "图谱版本" in client.get("/versions").text
        out = events(client.post("/chat", json={"question": "依据呢？", "history": history}))
        first, second = requests
        assert first["model"] == MODEL and first["temperature"] == 0 and first["max_tokens"] == 4096
        assert first["reasoning_effort"] == "low" and first["stream"]
        assert [x["function"]["name"] for x in first["tools"]] == expected
        assert first["messages"][1:3] == history
        prompt = first["messages"][0]["content"]
        assert "只提案" in prompt and "<code>" not in prompt and "<final_answer>" not in prompt
        assert second["messages"][-1]["tool_call_id"] == "test"
        assert [e["type"] for e in out] == ["tool", "delta", "delta", "done"]
        assert "监护" in out[0]["result"]["原文"]
        html = out[-1]["html"]
        assert "<strong>有依据</strong>" in html and "<script>" not in html and "<img" not in html
        assert "监护" in client.get(out[-1]["links"][0]["url"]).text


@pytest.mark.parametrize("failure", ["offline", "missing", "loop"])
def test_errors_and_cap(tmp_path, failure):
    attempts = []

    def model(request):
        attempts.append(1)
        if failure == "offline":
            raise httpx.ConnectError("offline")
        if failure == "missing":
            return httpx.Response(404)
        return stream(call("update_apply", '{"change_set_id":"c","reviewer":"某人"}'))

    app = create_app(Service(Store(), materials_root=str(tmp_path)), transport=httpx.MockTransport(model))
    with TestClient(app) as client:
        out = events(client.post("/chat", json={"question": "先别生效"}))
    assert out[-1]["type"] == "error"
    if failure == "loop":
        assert len(attempts) == 12 and "12 步" in out[-1]["text"]
        assert "未确认" in out[0]["result"]["错误"]
    else:
        assert "Ollama" in out[-1]["text"]


def test_uploaded_set_and_report(full, tmp_path):
    root = tmp_path / "作业 材料"
    service = Service(full, materials_root=str(root))
    with TestClient(create_app(service)) as client:
        assert client.post("/check", files={"files": ("test.exe", b"x")}).status_code == 400
        assert client.post("/check", files={"files": ("../x.pdf", b"x")}).status_code == 400
        sample = ROOT / "data/jobs/污水池清淤-0603"
        files = [("files", (f.name, f.read_bytes())) for f in sample.iterdir() if f.is_file()]
        response = client.post("/check", data={"title": "上传测试"}, files=files)
        assert response.status_code == 200 and response.url.path.startswith("/job/J-")
        assert "不得作业" in response.text and "否决项问题" in response.text and "/kg/node/" in response.text
        folder, = root.iterdir()
        assert len(list(folder.iterdir())) == len(files) == 11
        assert full.get_job(folder.name)["title"] == "上传测试"
        bad = client.post("/check", files={"files": ("损坏.docx", b"bad")})
        assert "无法判断" in bad.text and "材料解析提示" in bad.text
        assert len(list(root.iterdir())) == 2


def test_multiple_calls_replanned_without_duplicate_writes(tmp_path):
    def model(request):
        messages = json.loads(request.content)["messages"]
        if len(messages) == 2:
            duplicate = call("feedback_submit", "{}")["tool_calls"][0]
            return stream({"tool_calls": [duplicate, dict(duplicate, index=1)]})
        assert "均未执行" in messages[-1]["content"]
        return stream({"content": "请明确要调整的单位。"})

    service = Service(Store(), materials_root=str(tmp_path))
    with TestClient(create_app(service, transport=httpx.MockTransport(model))) as client:
        out = events(client.post("/chat", json={"question": "提交一个修改建议"}))
    assert [e["type"] for e in out] == ["delta", "done"]
    assert not service.pending_changes()["待确认"]
