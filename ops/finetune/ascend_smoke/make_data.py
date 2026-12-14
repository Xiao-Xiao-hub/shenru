"""从法规正文构造定长工具对话。只用于计时。"""
import argparse
import json
from pathlib import Path
from transformers import AutoTokenizer

parser = argparse.ArgumentParser()
parser.add_argument("--model", default="model")
parser.add_argument("--source", type=Path, required=True, help="data/seed/norms/MEM13-2023.md")
parser.add_argument("--output", type=Path, default=Path("data"))
args = parser.parse_args()
if args.source.name != "MEM13-2023.md":
    raise ValueError("请输入 MEM13-2023.md")
tok = AutoTokenizer.from_pretrained(args.model)
body = args.source.read_text().split("第一条", 1)[-1]
ids = tok(body, add_special_tokens=False)["input_ids"]
args.output.mkdir(parents=True, exist_ok=True)
for limit in (2048, 4096, 8192):
    lengths = []
    with (args.output / f"{limit}.jsonl").open("w") as out:
        for i in range(64):
            answer = body[i * 11:i * 11 + 90]
            msgs = [{"role":"system","content":"依据检索到的法规原文作答。"},
                    {"role":"user","content":f"请摘录检索结果第 {i+1} 组的规定。"},
                    {"role":"assistant","content":"我将查阅法规。"},
                    {"role":"tool","content":""},
                    {"role":"assistant","content":answer}]
            start = i * 53 % len(ids)
            source = (ids * (3 + limit // len(ids)))[start:]
            def count():
                return len(tok.apply_chat_template(msgs, tokenize=True, enable_thinking=False, return_dict=False))
            budget = limit - 40 - count()
            for _ in range(5):
                msgs[3]["content"] = tok.decode(source[:budget])
                n = count()
                if abs(n - (limit - 40)) <= 2:
                    break
                budget += limit - 40 - n
            assert limit - 60 <= n <= limit - 20
            lengths.append(n)
            out.write(json.dumps({"messages": msgs}, ensure_ascii=False) + "\n")
    print(limit, len(lengths), min(lengths), max(lengths))
