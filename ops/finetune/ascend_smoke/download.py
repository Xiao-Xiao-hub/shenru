# 910B 真机已验证（2026-11-23，贵阳一 cn-southwest-2，modelarts.bm.npu.arm.1snt9b1，pytorch_2.10.0-cann_9.1.0-py_3.12-hce_2.0.2607.1-aarch64-snt9b）
"""在工作盘执行，记录每个权重分片的 SHA-256 和实际下载耗时。"""
import hashlib
import json
import time
from pathlib import Path
from modelscope import snapshot_download

start = time.monotonic()
snapshot_download("Qwen/Qwen3.5-9B", local_dir="model", max_workers=8)
elapsed = time.monotonic() - start
root = Path("model")
parts = sorted(set(json.loads((root / "model.safetensors.index.json").read_text())["weight_map"].values()))
files = {}
for part in parts:
    path = root / part
    with path.open("rb") as stream:
        files[part] = {"bytes": path.stat().st_size, "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}
Path("weights.json").write_text(json.dumps({"download_seconds": elapsed, "files": files}, indent=2))
print("权重就绪", sum(x["bytes"] for x in files.values()), elapsed)
