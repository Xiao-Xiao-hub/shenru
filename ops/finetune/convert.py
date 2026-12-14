"""生成两种框架的对话行；直连规划与作答在部署中是两个独立上下文。"""

import argparse
import json
import os
from pathlib import Path

from eval.e5_run import PLAN_SYS

from .common import PILOT, WORK, dump, rows, save, sha
from .dedup import corpus, norm
from .raft import messages
from .trace import SCHEMAS, msg


def style_for(item):
    return "直连" if int(sha("format/" + item)[:8], 16) % 5 == 0 else "Nexent"


def canonical(r, style, system):
    q = r["question"]
    if style == "直连":
        plan = [msg("system", PLAN_SYS), msg("user", q), msg("assistant", r["plan"])]
        chat = messages(q, r["views"]) + [msg("assistant", r["answer"])]
        return [{"messages": plan}, {"messages": chat, "tools": SCHEMAS}]
    chat = [msg("system", system), msg("user", q)]
    for c in r["views"]:
        params = c["args"].copy()
        if c["name"] == "regulation_lookup":
            params.setdefault("date", "")
            if params.get("budget") == 8500:
                params.pop("budget")
        args = ", ".join(k + "=" + dump(v) for k, v in params.items())
        chat.append(msg("assistant", f"<code>\nprint({c['name']}({args}))\n</code>"))
        chat.append(msg("user", "Execution logs:\n" + dump(c["result"])))
    chat.append(
        msg("assistant", "<final_answer>\n" + r["answer"] + "\n</final_answer>")
    )
    return [{"messages": chat}]


def convert(row, framework):
    result = []
    names = {
        "assistant": "gpt",
        "user": "human",
        "tool_call": "function_call",
        "tool_response": "observation",
        "system": "system",
    }
    for m in row["messages"]:
        role = m["role"]
        value = m["content"]
        if m.get("tool_calls"):
            fn = m["tool_calls"][0]["function"]
            role = "tool_call"
            value = dump({"name": fn["name"], "arguments": json.loads(fn["arguments"])})
        elif role == "tool":
            role = "tool_response"
        if framework == "swift":
            turn = {"role": role, "content": value}
            if role in ("assistant", "tool_call"):
                turn["loss"] = True
        else:
            turn = {"from": names[role], "value": value}
        result.append(turn)
    out = {"messages" if framework == "swift" else "conversations": result}
    if "tools" in row:
        schemas = (
            row["tools"]
            if framework == "swift"
            else [t["function"] for t in row["tools"]]
        )
        out["tools"] = dump(schemas)
    return out


def lines(path, items):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text("".join(dump(x) + "\n" for x in items))
    tmp.replace(path)


class Length:
    def __init__(self, directory):
        from jinja2 import Environment
        from tokenizers import Tokenizer

        self.tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        env = Environment(trim_blocks=True, lstrip_blocks=True)
        env.filters["tojson"] = lambda x: json.dumps(x, ensure_ascii=False)
        self.template = env.from_string((directory / "chat_template.jinja").read_text())

    def count(self, row):
        data = json.loads(dump(row))
        for m in data["messages"]:
            for tc in m.get("tool_calls", []):
                tc["function"]["arguments"] = json.loads(tc["function"]["arguments"])
        text = self.template.render(
            **data, enable_thinking=False, add_generation_prompt=False
        )
        return len(self.tokenizer.encode(text, add_special_tokens=False).ids)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tokenizer", type=Path, default=WORK / "tokenizer")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    meter = Length(a.tokenizer)
    system = json.loads((PILOT / "nexent_prompt.json").read_text())["system"]
    forbidden = {norm(q) for _, _, q in corpus()}
    verdicts = {v["id"]: v for v in rows("screen")}
    decisions = {v["id"]: v for v in rows("dedup")}
    traces = {v["id"]: v for v in rows("traces")}
    audit = PILOT / "audit.jsonl"
    reviewed = (
        {r["id"]: r for r in map(json.loads, audit.read_text().splitlines())}
        if audit.exists()
        else {}
    )
    result = []
    rejects = []
    lengths = []
    for r in rows("raft"):
        verdict = verdicts.get(r["id"], {})
        style = style_for(r["id"])
        bundle = canonical(r, style, system)
        sizes = [meter.count(b) for b in bundle]
        decision = decisions.get(r["id"], {})
        if decision.get("reason") or decision.get("question") != r["question"]:
            continue
        lengths.append(
            {
                "id": r["id"],
                "style": style,
                "kind": r["kind"],
                "missing": r["missing"],
                "tokens": sizes,
            }
        )
        reason = list(verdict.get("reasons", ["待独立评审"]))
        allowed = (
            verdict.get("candidate_sha256") == sha(dump(r))
            and verdict.get("passed") is True
            and verdict.get("judge")
            not in (
                None,
                r["teacher"],
            )
        )
        if reviewed.get(r["id"], {}).get("pass") is False:
            allowed = False
            reason.append("逐题复核：" + reviewed[r["id"]]["note"])
        if max(sizes) > 8192:
            allowed = False
            reason.append("完整消息超过8192 token")
        serialized = [norm(dump(b["messages"])) for b in bundle]
        if any(q in chat for chat in serialized for q in forbidden):
            allowed = False
            reason.append("消息含隔离题干")
        if allowed:
            for i, b in enumerate(bundle):
                result.append(
                    dict(
                        id=r["id"],
                        part=i,
                        format=style,
                        kind=r["kind"],
                        source_ids=r["source_ids"],
                        missing=r["missing"],
                        tokens=sizes[i],
                        teacher=r["teacher"],
                        judge=verdict["judge"],
                        loss_roles=["assistant"],
                        **b,
                    )
                )
        else:
            rejects.append(
                {
                    "id": r["id"],
                    "reasons": reason,
                    "question": r["question"],
                    "answer": r["answer"],
                }
            )
    resolved = {r["id"] for r in rejects + result}
    for q in rows("questions"):
        if q["id"] in resolved:
            continue
        reason = (
            decisions.get(q["id"], {}).get("reason")
            or traces.get(q["id"], {}).get("reason")
            or "待处理"
        )
        rejects.append({"id": q["id"], "question": q["question"], "reasons": [reason]})
    print(
        "加工候选、获准成品题、对话行",
        len(lengths),
        len({r["id"] for r in result}),
        len(result),
    )
    if a.dry_run:
        return
    lines(PILOT / "accepted.jsonl", result)
    lines(PILOT / "screening.jsonl", rejects)
    lines(PILOT / "lengths.jsonl", lengths)
    for f in ("swift", "factory"):
        lines(PILOT / (f + ".jsonl"), [convert(r, f) for r in result])
    save(
        PILOT / "dataset_info.json",
        {
            "shenru": {
                "file_name": "factory.jsonl",
                "formatting": "sharegpt",
                "columns": {"messages": "conversations", "tools": "tools"},
            }
        },
    )


if __name__ == "__main__":
    main()
