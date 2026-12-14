"""可选的向量检索：用一个能在 CPU 上离线运行的小型中文向量模型，补关键词检索对口语问法的不足。

口语问题和条文用语常常对不上字（“搭把手”对“参与作业”）。这里给义务和条款各算一个向量存进数据库，
检索时把“关键词排名”和“向量排名”按名次融合（RRF）。向量模型单独用不如关键词检索，融合后才更好（数字见 eval/e5_pack.py）。

- 模型默认 BAAI/bge-small-zh-v1.5（MIT 许可，ONNX，约 90MB，512 维），经 fastembed（Apache-2.0）在 CPU 上运行；
- 没装 fastembed、或模型文件不在本机时，检索自动退回只用关键词，其余功能不受影响；
- 向量按“节点编号 + 文本哈希”缓存在数据库的 vectors 表里，图谱更新后只补算变了的节点。

安装：uv sync --extra embed；首次使用会把模型下载到缓存目录（SHENRU_EMBED_CACHE，默认 ~/.cache/shenru-embed），之后离线可用。
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from .store import Node, Store

DEFAULT_MODEL = "BAAI/bge-small-zh-v1.5"
TYPES = ("Obligation", "Clause")


def node_text(n: Node) -> str:
    p = n.props
    if n.type == "Obligation":
        return f"{p.get('summary') or ''} {(p.get('text') or '')[:300]}".strip()
    return f"{n.label.split(' ', 1)[-1]} {p.get('text') or ''}"[:400]


class VectorIndex:
    def __init__(self, store: Store, model: str | None = None, cache_dir: str | None = None) -> None:
        import numpy as np                      # 没装就抛 ImportError，由调用方退回关键词检索
        from fastembed import TextEmbedding
        self.np = np
        self.store = store
        self.model_name = model or os.environ.get("SHENRU_EMBED_MODEL") or DEFAULT_MODEL
        cache = cache_dir or os.environ.get("SHENRU_EMBED_CACHE") or str(Path.home() / ".cache/shenru-embed")
        offline = os.environ.get("SHENRU_EMBED_OFFLINE") == "1"
        if self.model_name == "Xenova/bge-large-zh-v1.5":
            from fastembed.common.model_description import ModelSource, PoolingType
            if not any(m["model"] == self.model_name for m in TextEmbedding.list_supported_models()):
                TextEmbedding.add_custom_model(self.model_name, pooling=PoolingType.CLS, normalization=True,
                    sources=ModelSource(hf=self.model_name), dim=1024, model_file="onnx/model_quantized.onnx",
                    license="mit", size_in_gb=.327)
        self.model = TextEmbedding(self.model_name, cache_dir=cache, local_files_only=offline,
                                   providers=["CPUExecutionProvider"], threads=int(os.environ.get("SHENRU_EMBED_THREADS", "4")),
                                   **({"specific_model_path": os.environ["SHENRU_EMBED_MODEL_PATH"]} if os.environ.get("SHENRU_EMBED_MODEL_PATH") else {}))
        pg = store.backend_name == "opengauss"
        self.datavec = pg and bool(store.db.execute(
            "SELECT 1 FROM pg_catalog.pg_type t JOIN pg_catalog.pg_operator o ON o.oprleft=t.oid "
            "WHERE t.typname='vector' AND o.oprright=t.oid AND o.oprname='<#>'"
        ).fetchone())
        vector_type = "vector" if self.datavec else ("BYTEA" if pg else "BLOB")
        table = "TEMP TABLE" if pg and store.temporary else "TABLE"
        store.db.execute(f"CREATE {table} IF NOT EXISTS vectors (node_id TEXT NOT NULL, model TEXT NOT NULL, "
                         f"text_hash TEXT NOT NULL, vec {vector_type} NOT NULL, PRIMARY KEY (node_id, model))")
        self._version: int | None = None
        self._ids: list[str] = []
        self._matrix: Any = None
        self._pos: dict[str, int] = {}

    def _sync(self) -> None:
        """让向量表与当前图谱一致：只给新出现或文本变了的节点补算。"""
        v = self.store.current_version()
        if v == self._version:
            return
        np = self.np
        columns = "node_id, text_hash" if self.datavec else "node_id, text_hash, vec"
        rows = self.store.db.execute(f"SELECT {columns} FROM vectors WHERE model = ?", [self.model_name])
        have = {r["node_id"]: (r["text_hash"], None if self.datavec else r["vec"]) for r in rows}
        nodes = [n for t in TYPES for n in self.store.nodes(t) if n.status != "rejected"]
        texts = {n.node_id: node_text(n) for n in nodes}
        hashes = {k: hashlib.sha1(t.encode()).hexdigest() for k, t in texts.items()}
        todo = [k for k in texts if k not in have or have[k][0] != hashes[k]]
        if todo:
            if self.store.backend_name == "opengauss":
                param = "CAST(? AS vector)" if self.datavec else "?"
                statement = (f"INSERT INTO vectors (node_id, model, text_hash, vec) VALUES (?, ?, ?, {param}) "
                             "ON DUPLICATE KEY UPDATE text_hash=EXCLUDED.text_hash, vec=EXCLUDED.vec")
            else:
                statement = "INSERT OR REPLACE INTO vectors (node_id, model, text_hash, vec) VALUES (?, ?, ?, ?)"
            vecs = list(self.model.embed([texts[k] for k in todo], batch_size=64))
            for k, vec in zip(todo, vecs):
                vec = (vec / np.linalg.norm(vec)).astype("float32")
                value = str(vec.tolist()) if self.datavec else vec.tobytes()
                have[k] = (hashes[k], value)
                self.store.db.execute(statement, [k, self.model_name, hashes[k], value])
            self.store.db.commit()
        self._ids = list(texts)
        if not self.datavec:
            self._matrix = np.vstack([np.frombuffer(have[k][1], dtype="float32") for k in self._ids]) if self._ids else None
        self._pos = {k: i for i, k in enumerate(self._ids)}
        self._version = v

    def similarities(self, query: str, *, limit: int | None = None) -> dict[str, float]:
        """问题与每个义务、条款的余弦相似度。"""
        self._sync()
        if not self._ids:
            return {}
        np = self.np
        q = np.asarray(next(iter(self.model.query_embed([query]))), dtype="float32")
        q /= np.linalg.norm(q)
        if self.datavec:
            # 保留与内存索引相同的现行节点；条款被替换后，旧缓存不能进入候选集。
            sql = ("SELECT v.node_id, -(v.vec <#> CAST(? AS vector)) AS score "
                   "FROM vectors v JOIN nodes n ON n.node_id=v.node_id "
                   "WHERE v.model=? AND n.removed_in IS NULL AND n.status<>'rejected' "
                   "AND n.type IN ('Obligation','Clause') "
                   "ORDER BY score DESC, CASE WHEN n.type='Obligation' THEN 0 ELSE 1 END, n.node_id")
            args = [str(q.tolist()), self.model_name]
            if limit is not None:
                sql += " LIMIT ?"
                args.append(limit)
            return {row["node_id"]: float(row["score"]) for row in self.store.db.execute(sql, args)}
        sims = self._matrix @ q
        if limit is not None:
            order = np.argsort(-sims, kind="stable")[:limit]
            return {self._ids[i]: float(sims[i]) for i in order}
        return {k: float(sims[i]) for k, i in self._pos.items()}


def open_index(store: Store, model: str | None = None) -> VectorIndex | None:
    """能用就返回向量索引；缺依赖或缺模型文件时返回 None（检索退回关键词）。"""
    try:
        return VectorIndex(store, model)
    except Exception:
        return None


def prebuild(store: Store, model: str | None = None) -> int | None:
    """建库后先把向量表算好，返回向量条数；向量检索不可用时返回 None。

    向量表是按需补算的：新库第一次检索要给两千多个条款和义务现算向量，CPU 上要一两分钟，
    平台调用工具等不了这么久（2026-11-24 换库后的首轮九题有七题因此超时）。
    """
    index = open_index(store, model)
    if index is None:
        return None
    index._sync()
    return len(index._ids)


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser(description="给已有的慎入图谱库预先算好向量表（服务启动前做一次）")
    ap.add_argument("--db", default="data/shenru.db")
    a = ap.parse_args()
    store = Store(a.db)
    n = prebuild(store)
    store.close()
    print("向量检索不可用（未安装 embed 依赖或本机没有向量模型），已跳过" if n is None else f"向量表已就绪：{n} 条")


if __name__ == "__main__":
    main()
