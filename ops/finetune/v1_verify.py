"""仅用两种官方框架的 CPU 预处理读取数据，核对长度与损失屏蔽；不加载模型权重。"""

import argparse
import json
from copy import deepcopy
from pathlib import Path


def encoders(tokdir, datadir):
    from llamafactory.data.converter import SharegptDatasetConverter
    from llamafactory.data.parser import get_dataset_list
    from llamafactory.data.processor.supervised import SupervisedDatasetProcessor
    from llamafactory.data.template import get_template_and_fix_tokenizer
    from llamafactory.hparams import DataArguments
    from swift.model import get_model_processor
    from swift.template import get_template
    from transformers import AutoTokenizer

    _, proc = get_model_processor(
        str(tokdir), model_type="qwen3_5", load_model=False, download_model=False
    )
    st = get_template(
        proc,
        template_type="qwen3_5",
        enable_thinking=False,
        loss_scale="default+ignore_empty_think",
        max_length=65536,
    )
    st.set_mode("train")
    ftok = AutoTokenizer.from_pretrained(tokdir, local_files_only=True)
    args = DataArguments(
        template="qwen3_5_nothink",
        train_on_prompt=False,
        mask_history=False,
        cutoff_len=65536,
    )
    conv = SharegptDatasetConverter(get_dataset_list(["shenru"], str(datadir))[0], args)
    processor = SupervisedDatasetProcessor(
        get_template_and_fix_tokenizer(ftok, args), ftok, proc, args
    )

    def swift(row):
        enc = st.encode(row)
        return enc["input_ids"], enc["labels"]

    def factory(row):
        v = conv({"tools": "", **row})
        return processor._encode_data_example(
            v["_prompt"], v["_response"], v["_system"], v["_tools"], [], [], []
        )

    return {"swift": swift, "factory": factory}


def verify(datadir, tokdir):
    from datasets import load_dataset

    enc = encoders(tokdir, datadir)
    report = {}
    for f, encode in enc.items():
        metrics = []
        tested = set()
        for side in ["train", "val"]:
            p = datadir / f"{side}.{f}.jsonl"
            if not p.exists():
                continue
            ds = load_dataset("json", data_files=str(p), split="train")
            for idx, row in enumerate(ds, 1):
                ids, labels = encode(row)
                targets = [x for x in labels if x != -100]
                assert 0 < len(targets) < len(ids), (f, side, idx)
                msgs = row.get("messages", row.get("conversations"))
                roles = tuple(m.get("role", m.get("from")) for m in msgs)
                if roles not in tested:
                    # 只改输入轮，在真编码器上比对全部监督 token 是否逐个不变。
                    copy = deepcopy(row)
                    for m in copy.get("messages", copy.get("conversations")):
                        role = m.get("role", m.get("from"))
                        key = "content" if "content" in m else "value"
                        if role in (
                            "system",
                            "user",
                            "human",
                            "tool_response",
                            "observation",
                        ):
                            m[key] += " 仅供本机屏蔽校验。"
                    changed, mask = encode(copy)
                    assert (
                        changed != ids and [x for x in mask if x != -100] == targets
                    ), (f, side, idx, "输入轮屏蔽")
                    for j, role in enumerate(roles):
                        if role not in (
                            "assistant",
                            "gpt",
                            "function_call",
                            "tool_call",
                        ):
                            continue
                        probe = deepcopy(row)
                        turn = probe.get("messages", probe.get("conversations"))[j]
                        key = "content" if "content" in turn else "value"
                        if role in ("tool_call", "function_call"):
                            fn = json.loads(turn[key])
                            fn["arguments"]["本机掩码核对"] = "唯一变化"
                            turn[key] = json.dumps(fn, ensure_ascii=False)
                        else:
                            turn[key] += "仅本机核对监督边界。"
                        _, target_mask = encode(probe)
                        assert [x for x in target_mask if x != -100] != targets, (
                            f,
                            side,
                            idx,
                            j,
                            "助手轮未计入",
                        )
                    tested.add(roles)
                metrics.append(
                    {
                        "split": side,
                        "line": idx,
                        "tokens": len(ids),
                        "loss_tokens": len(targets),
                    }
                )
        report[f] = {
            "rows": len(metrics),
            "length_max": max(r["tokens"] for r in metrics),
            "mask_patterns": len(tested),
            "over8k": [r for r in metrics if r["tokens"] > 8192],
            "loss_tokens": sum(r["loss_tokens"] for r in metrics),
        }
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--tokenizer", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    res = verify(a.data, a.tokenizer)
    a.out.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
    print(res)
    if any(v["over8k"] for v in res.values()):
        raise SystemExit("框架真实编码超长，按 split/line 剔除整题并重导出")
