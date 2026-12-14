"""可选 CPU 离线交叉编码器；模型缺失或推理失败不阻断原有检索。"""
from __future__ import annotations

from collections import OrderedDict
import math
import os
from pathlib import Path
import threading
import time

DEFAULT_MODEL = "BAAI/bge-reranker-v2-m3-int8"


class Reranker:
    def __init__(self, cache_dir=None, model=None, *, offline=True, chars=240, threads=4):
        from fastembed.rerank.cross_encoder import TextCrossEncoder
        self.model_name = model or DEFAULT_MODEL
        self.chars = chars
        self.model = TextCrossEncoder(self.model_name,
            cache_dir=cache_dir or os.environ.get("SHENRU_RERANK_CACHE") or str(Path.home()/".cache/shenru-rerank"),
            local_files_only=offline, providers=["CPUExecutionProvider"], threads=threads)
        self.lock = threading.Lock()
        self.cache = OrderedDict()
        self.last_seconds = 0.0

    def scores(self, query, documents):
        texts = [str(s)[:self.chars] for s in documents]
        keys = [(query[:240], s) for s in texts]
        with self.lock:
            missing = list(dict.fromkeys(k for k in keys if k not in self.cache))
            start = time.perf_counter()
            if missing:
                raw = list(self.model.rerank(query[:240], [k[1] for k in missing], batch_size=8))
                if len(raw) != len(missing) or not all(math.isfinite(float(s)) for s in raw):
                    raise ValueError("重排分数不完整或不是有限数")
                for key, score in zip(missing, raw):
                    self.cache[key] = 1/(1+math.exp(-max(-80, min(80, float(score)))))
            values = [self.cache[k] for k in keys]
            self.last_seconds = time.perf_counter()-start
            while len(self.cache) > 12000:
                self.cache.popitem(last=False)
            return values


def open_reranker():
    if os.environ.get("SHENRU_RERANK") != "1":
        return None
    try:
        return Reranker(chars=int(os.environ.get("SHENRU_RERANK_CHARS", "240")),
                        threads=int(os.environ.get("SHENRU_RERANK_THREADS", "4")))
    except Exception:
        return None
