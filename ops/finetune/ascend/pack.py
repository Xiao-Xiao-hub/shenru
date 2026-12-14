# 910B 真机已验证（2026-11-23 至 24 日，贵阳一，单卡 910B4；本阶段使用保留的 ModelArts 工作盘）。
"""保存校验清单，归档适配器、配置与训练统计，不打包优化器、凭据或环境变量。"""

import hashlib
import json
import os
import sys
import tarfile
from pathlib import Path

adapter, train, export = map(Path, sys.argv[1:])


intermediate = Path(os.environ.get("INTERMEDIATE_DIR", export))


def digest(path):
    with path.open("rb") as stream:
        return dict(
            bytes=path.stat().st_size,
            sha256=hashlib.file_digest(stream, "sha256").hexdigest(),
        )


manifest = export / "artifacts.json"
if manifest.exists():
    saved = json.loads(manifest.read_text())["delivery"]
    if f"{adapter.name}-lora.tar.gz" not in saved:
        raise ValueError("导出目录与所选存档不一致")
    for name, recorded in saved.items():
        if digest(export / name) != recorded:
            raise ValueError(f"已有交付文件的 SHA-256 不符 {name}")
    sys.exit(0)

merged = {
    f.name: digest(f)
    for f in sorted((intermediate / "merged").iterdir())
    if f.is_file()
}
(export / "merged-manifest.json").write_text(json.dumps(merged, indent=2))
lora = export / f"{adapter.name}-lora.tar.gz"
with tarfile.open(lora, "w:gz", compresslevel=1) as tar:
    for name in [
        "adapter_model.safetensors",
        "adapter_config.json",
        "additional_config.json",
        "README.md",
    ]:
        path = adapter / name
        if path.is_file():
            tar.add(path, arcname=f"{adapter.name}/{name}")
logs = export / "training-logs.tar.gz"
with tarfile.open(logs, "w:gz") as tar:
    for name in [
        "backend.jsonl",
        "start.utc",
        "end.utc",
        "hbm.csv",
        "steps.jsonl",
        "loss.jsonl",
        "logging.jsonl",
    ]:
        tar.add(train / name, arcname=name)
    if (train / "early-stop.jsonl").is_file():
        tar.add(train / "early-stop.jsonl", arcname="early-stop.jsonl")
    tar.add("selection.json", arcname="selection.json")
    for p in sorted(train.glob("checkpoint-*/trainer_state.json")):
        tar.add(p, arcname=str(p.relative_to(train)))
files = [export / "model-Q4_K_M.gguf", lora, logs]
meta = {
    "merged": {
        "bytes": sum(v["bytes"] for v in merged.values()),
        "manifest": digest(export / "merged-manifest.json"),
    },
    "f16": digest(intermediate / "model-f16.gguf"),
    "delivery": {p.name: digest(p) for p in files},
}
tmp = manifest.with_suffix(".tmp")
tmp.write_text(json.dumps(meta, indent=2))
tmp.replace(manifest)
