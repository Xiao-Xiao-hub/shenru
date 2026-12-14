"""在原始权重和选中适配器上各生成一次，与参考答案分开记录实际回复。"""

import hashlib
import json
import os
from pathlib import Path

import torch
from peft import PeftModel
from swift import get_model_processor

model, processor = get_model_processor(
    os.environ["MODEL"],
    model_type="qwen3_5",
    torch_dtype=torch.bfloat16,
    device_map={"": "npu:0"},
    attn_impl="sdpa",
)
tok = processor.tokenizer
examples = [json.loads(x) for x in Path("validation20.jsonl").read_text().splitlines()]
assert len(examples) == 20 and len({r["line"] for r in examples}) == 20
for version in ("base", "lora"):
    if version == "lora":
        model = PeftModel.from_pretrained(model, os.environ["ADAPTER"])
    model.eval()
    out = Path(f"compare-{version}.jsonl")
    done = (
        {r["line"] for r in map(json.loads, out.read_text().splitlines())}
        if out.exists()
        else set()
    )
    with out.open("a") as stream, torch.inference_mode():
        for r in examples:
            if r["line"] in done:
                continue
            prompt = r["input_ids"]
            ids = torch.tensor([prompt], device=model.device)
            generated = model.generate(
                input_ids=ids,
                attention_mask=torch.ones_like(ids),
                do_sample=False,
                num_beams=1,
                max_new_tokens=768,
                use_cache=True,
                eos_token_id=tok.convert_tokens_to_ids("<|im_end|>"),
                pad_token_id=tok.pad_token_id,
            )
            tokens = generated[0, ids.shape[1] :].tolist()
            raw = tok.decode(tokens, skip_special_tokens=False)
            note, tag, answer = raw.split("<|im_end|>")[0].partition("</think>")
            print(
                json.dumps(
                    {
                        "line": r["line"],
                        "id": r["id"],
                        "version": version,
                        "tokens": len(tokens),
                        "prompt_sha256": hashlib.sha256(
                            json.dumps(prompt, separators=(",", ":")).encode()
                        ).hexdigest(),
                        "raw": raw,
                        "note": note.strip() if tag else "",
                        "answer": answer.strip() if tag else "",
                        "thinking_closed": bool(tag),
                        "ended": tokens[-1] == tok.convert_tokens_to_ids("<|im_end|>"),
                    },
                    ensure_ascii=False,
                ),
                file=stream,
                flush=True,
            )
