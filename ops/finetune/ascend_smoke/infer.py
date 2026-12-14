# 910B 真机已验证（2026-11-23，贵阳一 cn-southwest-2，modelarts.bm.npu.arm.1snt9b1，pytorch_2.10.0-cann_9.1.0-py_3.12-hce_2.0.2607.1-aarch64-snt9b）
"""加载指定 LoRA 做贪心解码，可将适配器合并到独立目录。"""
import os
import json
import time
from pathlib import Path
import torch
from peft import PeftModel
from swift import get_model_processor

model, processor = get_model_processor(os.path.abspath("model"), model_type="qwen3_5",
                                      torch_dtype=torch.bfloat16, device_map={"": "npu:0"}, attn_impl="sdpa")
adapter = os.environ["ADAPTER_PATH"]
model = PeftModel.from_pretrained(model, adapter).eval()
tok = getattr(processor, "tokenizer", processor)
prompt = "请用一句中文说明，进入有限空间作业前应先做什么。"
ids = tok.apply_chat_template([{"role":"user", "content":prompt}], tokenize=True,
                              add_generation_prompt=True, enable_thinking=False,
                              return_tensors="pt", return_dict=True).to(model.device)
with torch.inference_mode():
    generated = model.generate(**ids, do_sample=False, max_new_tokens=64)
answer = tok.decode(generated[0, ids["input_ids"].shape[1]:], skip_special_tokens=True).strip()
if "\ufffd" in answer or not any("\u4e00" <= c <= "\u9fff" for c in answer):
    raise RuntimeError(f"未得到可读中文回答 {answer!r}")
print(json.dumps({"adapter": adapter, "prompt": prompt, "answer": answer}, ensure_ascii=False))
if os.environ.get("MERGE_DIR"):
    out = Path(os.environ["MERGE_DIR"])
    out.mkdir(parents=True, exist_ok=False)
    start = time.monotonic()
    model.merge_and_unload().save_pretrained(out, safe_serialization=True, max_shard_size="5GB")
    processor.save_pretrained(out)
    print(json.dumps({"merge_seconds":time.monotonic()-start,
                      "bytes":sum(p.stat().st_size for p in out.rglob("*") if p.is_file())}))
