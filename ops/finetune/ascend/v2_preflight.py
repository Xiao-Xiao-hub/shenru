"""在 Mac 和昇腾的实际 ms-swift 训练入口复核 token、监督位置和批次计量。"""

import hashlib
import json
import os
from pathlib import Path

from swift import get_model_processor, get_template
from swift.dataset import load_dataset
import v2_swift  # noqa: F401


def digest(values):
    return hashlib.sha256(
        json.dumps(values, separators=(",", ":")).encode()
    ).hexdigest()


def template_for(model):
    _, processor = get_model_processor(
        str(model), model_type="qwen3_5", load_model=False, download_model=False
    )
    template = get_template(
        processor,
        template_type="qwen3_5",
        enable_thinking=True,
        preserve_thinking=False,
        add_non_thinking_prefix=True,
        loss_scale="default+ignore_empty_think",
        max_length=8192,
    )
    template.set_mode("train")
    return template


def main():
    model = os.environ["MODEL"]
    template = template_for(model)
    proof = []
    refs = json.loads(Path("mac-format.json").read_text())
    dataset, _ = load_dataset(
        str(Path("format15.jsonl").resolve()), shuffle=False, strict=True
    )
    for ref, row in zip(refs, dataset, strict=True):
        encoded = template.encode(row)
        current = {k: digest(encoded[k]) for k in ("input_ids", "labels")}
        assert all(current[k] == ref[k] for k in current), ref["id"]
        proof.append({**ref, "一致": True})
    Path("format-proof.json").write_text(
        json.dumps(proof, ensure_ascii=False, indent=2)
    )
    samples, _ = load_dataset(
        str(Path("smoke160.jsonl").resolve()), shuffle=False, strict=True
    )
    records = []
    for row in samples:
        encoded = template.encode(row)
        records.append(
            {
                "input_sha256": digest(encoded["input_ids"]),
                "loss": sum(x != -100 for x in encoded["labels"][1:]),
            }
        )
    path = Path("mac-smoke.json")
    if os.environ.get("BUILD_MAC_REFERENCE") == "1":
        path.write_text(json.dumps(records))
    else:
        assert records == json.loads(path.read_text()), "160条冒烟输入与本机不符"
    print("15条序列和监督掩码一致，冒烟集监督 token", sum(r["loss"] for r in records))


if __name__ == "__main__":
    main()
