"""建库后预先算好向量表：避免服务第一次检索时现算而超时。"""
import shenru.embed as embed
from shenru.store import Store


class _Fake:
    def __init__(self):
        self._ids, self.synced = [], 0

    def _sync(self):
        self.synced += 1
        self._ids = ["a", "b", "c"]


def test_prebuild_syncs_once_and_reports_count(tmp_path, monkeypatch):
    fake = _Fake()
    monkeypatch.setattr(embed, "open_index", lambda store, model=None: fake)
    store = Store(tmp_path / "t.db")
    assert embed.prebuild(store) == 3
    assert fake.synced == 1
    store.close()


def test_prebuild_returns_none_when_vector_search_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(embed, "open_index", lambda store, model=None: None)
    store = Store(tmp_path / "t.db")
    assert embed.prebuild(store) is None
    store.close()
