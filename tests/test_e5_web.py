import json
from urllib.error import HTTPError, URLError

import pytest
from eval.e5_web import MAX_SUMMARY, MAX_TEXT, WEB_TOOLS, WebTools


class Response:
    def __init__(self, data):
        self.data = json.dumps(data).encode()
    def __enter__(self):
        return self
    def __exit__(self, *args):
        pass
    def read(self):
        return self.data


def test_search(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "secret")
    def opener(req, timeout):
        assert req.full_url == "https://api.deepseek.com/v1/tools/search"
        assert req.get_header("Authorization") == "Bearer secret"
        assert json.loads(req.data) == {"query": "测试", "count": 5, "need_content": False}
        return Response({"results": [{"title": "标题", "url": "https://example.com", "summary": "文" * (MAX_SUMMARY + 1), "date": None}]})
    result = WebTools(opener=opener).search("测试")
    assert result == {"query": "测试", "backend": "deepseek_search", "results": [{"title": "标题", "url": "https://example.com", "snippet": "文" * MAX_SUMMARY, "date": None, "truncated": True}]}
    assert [tool["name"] for tool in WEB_TOOLS] == ["web_search", "web_open"]
    for query in ("", "   ", "x" * 129):
        with pytest.raises(ValueError):
            WebTools(opener=opener).search(query)


def test_fetch(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "secret")
    def opener(req, timeout):
        assert req.full_url == "https://api.deepseek.com/v1/tools/fetch"
        assert json.loads(req.data) == {"url": "https://example.com/start"}
        return Response({"title": "Title", "content": "x" * (MAX_TEXT + 1)})
    result = WebTools(opener=opener).open("https://example.com/start")
    assert result == {"url": "https://example.com/start", "final_url": None, "title": "Title", "text": "x" * MAX_TEXT, "truncated": True, "backend": "deepseek_fetch"}
    for url in ("file:///etc/passwd", "https://user:pass@example.com"):
        with pytest.raises(ValueError):
            WebTools(opener=opener).open(url)


def test_retries_and_invalid_response(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "secret")
    attempts, delays = [], []
    def opener(req, timeout):
        attempts.append(1)
        if len(attempts) == 1:
            raise HTTPError(req.full_url, 429, "limited", {}, None)
        if len(attempts) == 2:
            raise URLError("network")
        return Response({"results": []})
    assert WebTools(opener=opener, sleep=delays.append).search("x")["results"] == []
    assert delays == [0.5, 1.0]
    with pytest.raises(RuntimeError, match="无效响应"):
        WebTools(opener=lambda *a, **k: Response({})).search("x")
