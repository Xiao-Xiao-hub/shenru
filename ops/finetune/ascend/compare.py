# 910B 真机已验证（2026-11-23 至 24 日，贵阳一，单卡 910B4）。
"""在金标准历史上逐个留空助手轮；对照使用同一训练模板的精确输入 token。"""

import argparse
import hashlib
import json
import os
from pathlib import Path

import torch
from peft import PeftModel
from swift import get_model_processor, get_template

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("base")
parser.add_argument("adapter")
parser.add_argument("validation", type=Path)
parser.add_argument("--check-inputs", action="store_true", help="仅核验模板和监督边界")
parser.add_argument("--max-new-tokens", type=int, default=768)
args = parser.parse_args()
model, processor = get_model_processor(
    os.path.abspath(args.base),
    model_type="qwen3_5",
    load_model=not args.check_inputs,
    torch_dtype=torch.bfloat16,
    device_map={"": "npu:0"},
    attn_impl="sdpa",
)
tokenizer = getattr(processor, "tokenizer", processor)
template = get_template(
    processor,
    template_type="qwen3_5",
    enable_thinking=False,
    loss_scale="default+ignore_empty_think",
    max_length=8192,
)
template.set_mode("train")
examples = []
for line, row in enumerate(args.validation.read_text().splitlines(), 1):
    sample = json.loads(row)
    history = sample["messages"]
    for index, turn in enumerate(history):
        if turn["role"] not in ("assistant", "tool_call") or turn.get("loss") is False:
            continue
        prefix = history[:index]
        gold = turn["content"]

        def encode(messages):
            return template.encode({**sample, "messages": messages})

        encoded = encode(prefix + [turn])
        masked_history = [
            {**m, "loss": False} if m["role"] in ("assistant", "tool_call") else m
            for m in prefix
        ]
        isolated = encode(masked_history + [turn])
        assert encoded["input_ids"] == isolated["input_ids"]
        cut = next(i for i, label in enumerate(isolated["labels"]) if label != -100)
        target = tokenizer.decode(encoded["input_ids"][cut:], skip_special_tokens=False)
        if turn["role"] == "tool_call":
            assert "<tool_call>" in target and json.loads(gold)["name"] in target, (
                line,
                index,
                target[:70],
            )
        else:
            assert target.strip().startswith(gold.strip()), (line, index, target[:70])
        examples.append((line, index, encoded["input_ids"][:cut], gold))
assert len({line for line, *_ in examples}) == len(
    args.validation.read_text().splitlines()
)
if args.check_inputs:
    print("已核验的监督轮数", len(examples))
    raise SystemExit(0)
for mode in ["base", "lora"]:
    if mode == "lora":
        model = PeftModel.from_pretrained(model, args.adapter)
    model.eval()
    result = Path(f"compare-{mode}.jsonl")
    complete = (
        {
            (r["line"], r["turn"])
            for r in map(json.loads, result.read_text().splitlines())
        }
        if result.exists()
        else set()
    )
    with result.open("a") as stream, torch.inference_mode():
        for line, turn, tokens, gold in examples:
            if (line, turn) in complete:
                continue
            ids = torch.tensor([tokens], dtype=torch.long, device=model.device)
            out = model.generate(
                input_ids=ids,
                attention_mask=torch.ones_like(ids),
                do_sample=False,
                num_beams=1,
                max_new_tokens=args.max_new_tokens,
                use_cache=True,
                pad_token_id=tokenizer.pad_token_id,
            )
            answer = out[0, ids.shape[1] :].tolist()
            print(
                json.dumps(
                    dict(
                        line=line,
                        turn=turn,
                        gold=gold,
                        prompt_sha256=hashlib.sha256(
                            json.dumps(tokens).encode()
                        ).hexdigest(),
                        prompt_tokens=len(tokens),
                        generated_tokens=len(answer),
                        cap=args.max_new_tokens,
                        output=tokenizer.decode(
                            answer[:-1]
                            if answer
                            and answer[-1]
                            in {
                                tokenizer.eos_token_id,
                                tokenizer.pad_token_id,
                                tokenizer.convert_tokens_to_ids("<|im_end|>"),
                            }
                            else answer,
                            skip_special_tokens=False,
                        ),
                    ),
                    ensure_ascii=False,
                ),
                file=stream,
                flush=True,
            )
            print(mode, line, turn, len(answer), flush=True)
