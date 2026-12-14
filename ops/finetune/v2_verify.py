"""用实际 Swift 数据加载器、训练编码器和固定版本 Ollama 渲染器核对交付文件。"""

import functools
import json
import operator
import random
import subprocess
from collections import Counter, defaultdict
from copy import deepcopy

from .common import ROOT, dump, save, sha
from .v2_format import api_messages
from .v2_grade import OUT, D, read
from .v2_release import encoder


def deployment():
    evidence = []
    for p in sorted((ROOT / "nexent/transcripts/v12-2").glob("*.json")):
        doc = read(p)
        events = Counter(
            json.loads(l[6:])["type"]
            for l in p.with_suffix(".sse").read_text().splitlines()
            if l.startswith("data: {")
        )
        evidence.append(
            {
                "文件": p.name,
                "回执哈希": sha(p.read_text()),
                "模型参数": doc["agent_configuration"]["model_params_override"],
                "事件": dict(events),
                "有最终回答": bool(doc["final_answer"]),
            }
        )
    return evidence


def factory_check():
    from llamafactory.data.converter import SharegptDatasetConverter
    from llamafactory.data.parser import get_dataset_list
    from llamafactory.data.processor.supervised import SupervisedDatasetProcessor
    from llamafactory.data.template import get_template_and_fix_tokenizer
    from llamafactory.hparams import DataArguments
    from swift import get_model_processor
    from transformers import AutoTokenizer

    tk = AutoTokenizer.from_pretrained(D / "tokenizer", local_files_only=True)
    _, proc = get_model_processor(
        str(D / "tokenizer"),
        model_type="qwen3_5",
        load_model=False,
        download_model=False,
    )
    args = DataArguments(
        template="qwen3_5",
        enable_thinking=None,
        train_on_prompt=False,
        mask_history=False,
        cutoff_len=65536,
    )
    cv = SharegptDatasetConverter(get_dataset_list(["shenru"], str(OUT))[0], args)
    model = SupervisedDatasetProcessor(
        get_template_and_fix_tokenizer(tk, args), tk, proc, args
    )
    lengths = []
    for side in ("train", "val"):
        for line in (OUT / (side + ".factory.jsonl")).open():
            row = json.loads(line)
            v = cv({"tools": "", **row})
            ids, labels = model._encode_data_example(
                v["_prompt"], v["_response"], v["_system"], v["_tools"], [], [], []
            )
            response = row["conversations"][-1]["value"]
            target = tk.decode(
                [x for x in labels if x != -100], skip_special_tokens=False
            )
            assert response in target and len(ids) <= 8192, (
                side,
                len(lengths),
                len(ids),
            )
            lengths.append(len(ids))
    return {"对话": len(lengths), "最大token": max(lengths), "完整正文受监督": True}


def integrity(prov):
    from .raft import REFUSAL
    from .v2_stats import rows

    blocked = set(
        functools.reduce(
            operator.iadd, read(OUT.parent / "v1/holdout.json")["excluded"].values(), []
        )
    )
    nodes = {}
    pairs = {}
    for side in ("train", "val"):
        sw = rows(OUT / (side + ".swift.jsonl"))
        lf = rows(OUT / (side + ".factory.jsonl"))
        selected = [r for r in prov if r["split"] == side]
        assert len(sw) == len(lf) == len(selected)
        nodes[side] = set()
        for i, (r, x, y) in enumerate(zip(selected, sw, lf, strict=True), 1):
            assert (
                r["line"] == i
                and r["swift_sha256"] == sha(dump(x))
                and r["factory_sha256"] == sha(dump(y))
            )
            nodes[side].update(r["source_ids"])
            if r["part"] == "作答":
                msg = api_messages(x)[-1]
                assert 0 < len(msg["thinking"]) <= 150
                reply = (
                    msg["content"]
                    .removeprefix("<final_answer>")
                    .removesuffix("</final_answer>")
                    .strip()
                )
                assert (reply == REFUSAL) == r["missing"]
            if r["category"] in ("撤依据", "恢复依据"):
                pairs.setdefault(r["origin"], {})[r["category"]] = r
        assert (
            nodes[side] == set(read(OUT / (side + ".sources.json")))
            and not blocked & nodes[side]
        )
    assert not nodes["train"] & nodes["val"]
    paired = [v for v in pairs.values() if "撤依据" in v]
    for pair in paired:
        a, b = pair["撤依据"], pair["恢复依据"]
        assert (
            a["question"] == b["question"]
            and a["split"] == b["split"]
            and a["source_ids"] == b["source_ids"]
            and a["format"] == b["format"]
        )
        assert a["view_sha256"] != b["view_sha256"] and not a["facts"] and b["facts"]
    return {
        "核验成品": len(prov),
        "同题成对": len(paired),
        "留出材料数": len(blocked),
        "验证节点交集": 0,
    }


def verify():
    from swift.dataset import load_dataset

    template, tok = encoder()
    selected = defaultdict(list)
    rows = list(map(json.loads, (OUT / "provenance.jsonl").read_text().splitlines()))
    for r in rows:
        selected[r["format"] if r["format"] == "Nexent" else r["part"]].append(r)
    loader = {
        s: load_dataset(str(OUT / (s + ".swift.jsonl")), shuffle=False, strict=True)[0]
        for s in ("train", "val")
    }
    results = []
    for kind, group in sorted(selected.items()):
        for r in random.Random("格式/20261124/" + kind).sample(group, 5):
            sw = loader[r["split"]][r["line"] - 1]
            think = kind != "规划"
            assert sw["chat_template_kwargs"]["enable_thinking"] is think
            enc = template.encode(sw)
            ids = enc["input_ids"]
            labels = enc["labels"]
            assert len(ids) == r["tokens"]
            msgs = api_messages(sw)
            tools = sw.get("tools") or []
            if isinstance(tools, str):
                tools = json.loads(tools)
            req = {"messages": msgs[:-1], "tools": tools, "think": think}
            text = json.loads(
                subprocess.check_output([D / "render"], input=dump(req).encode())
            )
            prefix = tok.encode(text, add_special_tokens=False)
            assert ids[: len(prefix)] == prefix, (
                kind,
                r["id"],
                "前缀",
                next((i for i, (x, y) in enumerate(zip(ids, prefix)) if x != y), None),
            )
            body = msgs[-1]["content"]
            note = msgs[-1].get("thinking", "")
            assert bool(note) == think
            whole = tok.decode(ids, skip_special_tokens=False)
            spans = [body]
            if note:
                spans.append(note)
            # 对每段使用训练序列中解码出的实际 token 边界，包含跨字节/跨字符的 token。
            supervised = tok.decode(
                [x for x in labels if x != -100], skip_special_tokens=False
            )
            for span in spans:
                assert span in supervised, (kind, r["id"], "目标未完整监督")
            end = ids.index(tok.convert_tokens_to_ids("<|im_end|>"), len(prefix))
            assert labels[len(prefix) : end] == ids[len(prefix) : end], (
                kind,
                r["id"],
                "最终回答内部存在不计损失的 token",
            )
            mutated = deepcopy(sw)
            for m in mutated["messages"]:
                if m["role"] in ("system", "user", "tool_response"):
                    m["content"] += "〔输入轮掩码核验〕"
            other = template.encode(mutated)
            assert other["input_ids"] != ids and [
                x for x in other["labels"] if x != -100
            ] == [x for x in labels if x != -100], (kind, r["id"], "输入受监督")
            assert whole.startswith(text) and whole[len(text) :].startswith(
                note or body
            )
            tag = f"{kind}-{r['id']}"
            save(
                D / "格式核验" / (tag + ".json"),
                {
                    "推理请求": req,
                    "推理前缀": text,
                    "推理token": prefix,
                    "训练token": ids,
                    "训练labels": labels,
                },
            )
            results.append(
                {
                    "类型": kind,
                    "题号": r["id"],
                    "分集": r["split"],
                    "行": r["line"],
                    "前缀token": len(prefix),
                    "相同": True,
                    "监督token": sum(x != -100 for x in labels),
                    "笔记生效": bool(note),
                    "正文生效": True,
                    "输入扰动不影响监督": True,
                    "提示哈希": sha(text),
                }
            )
    proof = {
        "渲染器": "Ollama v0.34.3 qwen3.5",
        "训练编码": "ms-swift 4.4.2 / transformers 5.12.1",
        "样本": results,
        "Nexent回执": deployment(),
        "完整性": integrity(rows),
    }
    factory = read(D / "格式核验/备用框架.json")
    assert factory["文件哈希"] == {
        s: sha((OUT / (s + ".factory.jsonl")).read_text()) for s in ("train", "val")
    }
    proof["LLaMA-Factory"] = factory
    save(D / "格式核验/结果.json", proof)
    save(OUT / "format_validation.json", proof)
    print("三类各五条实际训练前缀及损失边界通过")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--factory-only", action="store_true")
    if parser.parse_args().factory_only:
        result = factory_check() | {
            "版本": "LLaMA-Factory 0.9.5 / transformers 5.2.0",
            "文件哈希": {
                s: sha((OUT / (s + ".factory.jsonl")).read_text())
                for s in ("train", "val")
            },
        }
        save(D / "格式核验/备用框架.json", result)
    else:
        verify()
