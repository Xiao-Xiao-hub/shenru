"""在 Mac 上逐题对照，只用训练流水线已有的文本核验；不用评测题、也不执行生成的代码。"""

import argparse
import ast
import json
import re
from collections import defaultdict
from pathlib import Path

from eval.e5_run import parse_plan
from ops.finetune.screen import FACT, checks


def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def code_format(output):
    block = re.fullmatch(r"<code>\s*(.*?)\s*</code>", output.strip(), re.S)
    if (
        not block
        or not block[1]
        or re.search(r"</?(?:think|code|final_answer)>", block[1])
    ):
        return False
    try:
        return bool(ast.parse(block[1]).body)
    except SyntaxError:
        return False


def tool_call(output):
    block = re.fullmatch(r"<code>\s*(.*?)\s*</code>", output.strip(), re.S)
    if not block:
        return None
    try:
        tree = ast.parse(block[1])
        (expr,) = tree.body
        outer = expr.value
        (call,) = outer.args
        if not (
            isinstance(expr, ast.Expr)
            and isinstance(outer, ast.Call)
            and outer.func.id == "print"
            and not outer.keywords
            and isinstance(call, ast.Call)
            and call.func.id in {"regulation_lookup", "cite"}
        ):
            return None
        return call.func.id, {
            kw.arg: ast.literal_eval(kw.value) for kw in call.keywords
        }
    except (SyntaxError, AttributeError, TypeError, ValueError):
        return None


def final_text(output):
    block = re.fullmatch(
        r"<final_answer>\s*(.*?)\s*</final_answer>", output.strip(), re.S
    )
    valid = bool(
        block
        and block[1]
        and not re.search(r"</?(?:think|code|final_answer)>", block[1])
    )
    return (block[1] if valid else output.strip()), valid


def native_call(output):
    block = re.fullmatch(
        r"<tool_call>\s*<function=(regulation_lookup|cite)>\s*(.*?)\s*</function>\s*</tool_call>",
        output.strip(),
        re.S,
    )
    if not block:
        return None
    pattern = r"<parameter=([\w]+)>\s*(.*?)\s*</parameter>"
    args = {}
    for key, value in re.findall(pattern, block[2], re.S):
        if key in args:
            return None
        try:
            args[key] = json.loads(value)
        except ValueError:
            args[key] = value.strip()
    if re.sub(pattern, "", block[2], flags=re.S).strip() or not args:
        return None
    return block[1], args


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("results", type=Path)
    args = parser.parse_args()
    provenance = {
        r["line"]: r
        for r in rows(args.dataset / "provenance.jsonl")
        if r["split"] == "val"
    }
    sides = {
        key: {
            (r["line"], r["turn"]): r
            for r in rows(args.results / f"compare-{key}.jsonl")
        }
        for key in ("base", "lora")
    }
    counters = {k: defaultdict(lambda: [0, 0]) for k in sides}
    examples = []
    boundaries = {mode: dict(生成轮数=0, 边界后续写轮数=0, 达到生成上限=0) for mode in sides}
    for line, item in enumerate(rows(args.dataset / "val.swift.jsonl"), 1):
        meta = provenance[line]
        msgs = item["messages"]
        turns = [
            i
            for i, m in enumerate(msgs)
            if m["role"] in ("assistant", "tool_call") and m.get("loss") is not False
        ]
        native = meta["format"] == "直连"
        planning = native and meta["part"] == 0
        views = [
            {
                "name": json.loads(msgs[i]["content"])["name"]
                if native
                else tool_call(msgs[i]["content"])[0],
                "result": json.loads(
                    msgs[i + 1]["content"].removeprefix("Execution logs:\n")
                ),
            }
            for i in turns[:-1]
        ]
        paired = []
        for i in turns:
            a, b = [side[(line, i)] for side in sides.values()]
            assert (
                a["gold"] == b["gold"] == msgs[i]["content"]
                and a["prompt_sha256"] == b["prompt_sha256"]
            )
            # Qwen 的 im_end 标记划定助手消息的终点。另计生成器越过终点后续写的情况。
            replies = {}
            for mode, raw in (("base", a), ("lora", b)):
                replies[mode], marker, tail = raw["output"].partition("<|im_end|>")
                counts = boundaries[mode]
                counts["生成轮数"] += 1
                counts["边界后续写轮数"] += bool(marker and tail.strip())
                counts["达到生成上限"] += raw["generated_tokens"] == raw["cap"]
            paired.append(
                dict(
                    turn=i,
                    gold=a["gold"],
                    prompt_sha256=a["prompt_sha256"],
                    **replies,
                )
            )
        record = dict(
            id=meta["id"],
            line=line,
            clean_line=meta.get("clean_line", line),
            format=meta["format"],
            part=meta["part"],
            question=meta["question"],
            missing=meta["missing"],
            turns=paired,
            checks={},
        )
        for mode in sides:
            parse_call = native_call if native else tool_call
            calls = [parse_call(p[mode]) for p in paired[:-1]]
            codes_ok = (
                all(calls) if native else all(code_format(p[mode]) for p in paired[:-1])
            )
            plan = (
                json.dumps(calls[0][1].get("queries", [])) if calls and calls[0] else ""
            )
            answer, final_ok = final_text(paired[-1][mode])
            if native:
                answer = paired[-1][mode].strip()
                if planning:
                    try:
                        raw_plan = json.loads(answer)
                    except ValueError:
                        raw_plan = None
                    final_ok = isinstance(raw_plan, list) and bool(parse_plan(answer))
                    plan = answer
                else:
                    final_ok = bool(answer) and not re.search(
                        r"</?(?:tool_call|final_answer|think|code)\b|<\|im_", answer
                    )
            errors = (
                []
                if planning
                else checks(
                    dict(
                        **{k: meta[k] for k in ["missing", "kind", "source_ids"]},
                        answer=answer,
                        plan=plan,
                        views=views,
                    )
                )
            )
            points = [
                p
                for v in views
                for p in v["result"].get("作答要点", {}).get("必须写", [])
            ]
            metrics = {
                "必须写全部覆盖": not any(
                    e.startswith("必须写未逐项核实") for e in errors
                )
                if points
                else None,
                "数字与条款均有原值": not any(
                    e.startswith("找不到原值") for e in errors
                )
                if not planning and FACT.search(answer)
                else None,
                "缺依据固定拒答": "缺依据答案偏离固定模板" not in errors
                if meta["missing"] and not planning
                else None,
                "全部工具轮格式": codes_ok if calls else None,
                "最终轮标签": final_ok,
                "全部助手轮格式": codes_ok and final_ok,
            }
            for key, passed in metrics.items():
                if passed is not None:
                    counter = counters[mode][key]
                    counter[0] += int(passed)
                    counter[1] += 1
            record["checks"][mode] = dict(metrics=metrics, errors=errors)
        examples.append(record)
    assert len(examples) == len(provenance)
    (args.results / "生成对照.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in examples)
    )
    (args.results / "生成边界统计.json").write_text(
        json.dumps(boundaries, ensure_ascii=False, indent=2) + "\n"
    )
    (args.results / "对照统计.json").write_text(
        json.dumps(counters, ensure_ascii=False, indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
