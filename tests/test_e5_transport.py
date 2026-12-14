from urllib.error import HTTPError

import pytest

from eval import e5_transport as transport


def test_rate_limit_preserves_request_and_waits(monkeypatch):
    clock = [100.0]
    seen = []
    token = object()
    monkeypatch.setattr(transport, "_until", 0)
    monkeypatch.setattr(transport.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(transport.time, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay))

    def call(request, timeout):
        assert request is token and timeout == 600
        seen.append(clock[0])
        if len(seen) == 1:
            raise HTTPError("https://example.test", 429, "限流", {"Retry-After": "70"}, None)
        return "响应"

    monkeypatch.setattr(transport, "original_urlopen", call)
    assert transport.urlopen(token, timeout=120) == "响应"
    assert seen == [100, 170]


def test_other_errors_are_not_retried(monkeypatch):
    monkeypatch.setattr(transport, "_until", 0)
    monkeypatch.setattr(transport, "original_urlopen", lambda *a, **k: (_ for _ in ()).throw(
        HTTPError("https://example.test", 401, "未授权", {}, None)))
    with pytest.raises(HTTPError):
        transport.urlopen(object())
