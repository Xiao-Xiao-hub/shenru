"""老师规划和函数调用，按冻结配置取证，原样保存每次工具结果及原始回答。"""

import json

from eval.e5_run import PACK_SYS, PACK_TOOL, PLAN_SYS, TODAY, TOOLS, parse_plan
from shenru.api import Service
from shenru.embed import VectorIndex
from shenru.store import Store

from .common import PILOT, ROOT, active, dump, parse, record, request, rows, sha

SCHEMAS = [{"type": "function", "function": t} for t in (PACK_TOOL, TOOLS[1])]


def msg(role, content):
    return {"role": role, "content": content}


def graph():
    svc = Service(Store(ROOT / "data/shenru.db"))
    svc.today = TODAY
    svc._reranker_attempted = True
    svc.vectors = VectorIndex(svc.store)
    svc.vectors._sync()
    return svc


def holdout_markers(svc):
    held = json.loads((PILOT / "holdout.json").read_text())["excluded"]
    ids = [i for group in held.values() for i in group]
    return ids + [svc.store.get_node(i).label for i in ids]


def make_trace(r, svc, blocked):
    teacher = r["teacher"]
    item = r["id"]
    q = r["question"]
    plan_messages = [msg("system", PLAN_SYS), msg("user", q)]
    plan = request(teacher, "规划", item, plan_messages, 220)["content"]
    queries = parse_plan(plan)
    base = r | {"plan": plan, "calls": []}
    if not queries:
        return base | {"reason": "规划JSON无效"}
    convo = [msg("system", PACK_SYS), msg("user", q)]
    for step in range(6):
        action = request(teacher, "原始作答", item, convo, 1536, SCHEMAS)
        calls = action.get("tool_calls") or []
        if not step and not any(
            tc["function"]["name"] == "regulation_lookup" for tc in calls
        ):
            calls = [
                {
                    "id": "plan_lookup",
                    "type": "function",
                    "function": {
                        "name": "regulation_lookup",
                        "arguments": dump({"question": q}),
                    },
                }
            ]
        if not calls:
            return base | {"original_answer": action.get("content") or "", "reason": ""}
        convo.append(
            msg("assistant", action.get("content") or "") | {"tool_calls": calls}
        )
        for tc in calls:
            name = tc["function"]["name"]
            args = json.loads(tc["function"]["arguments"])
            if name == "regulation_lookup":
                if not base["calls"]:
                    args["question"] = q
                args.update(queries=queries, budget=8500)
                result = svc.regulation_lookup(**args)
            elif name == "cite":
                result = svc.cite(**args)
            else:
                return base | {"reason": "老师调用了未声明工具"}
            tc["function"]["arguments"] = dump(args)
            raw = dump(result)
            if any(marker in raw for marker in blocked):
                return base | {"reason": "检索触及留出案例"}
            if "错误" in result:
                return base | {"reason": "工具报错"}
            base["calls"].append(
                {
                    "name": name,
                    "args": args,
                    "result": result,
                    "sha256": sha(raw),
                    "call_id": tc["id"],
                }
            )
            convo.append(msg("tool", raw) | {"tool_call_id": tc["id"]})
    return base | {"reason": "六步未结束"}


def main():
    a = parse(__doc__, online=True)
    todo = [r for r in rows("dedup") if not r["reason"] and active(a, r, "traces")]
    print("规划+向量+8500字符，单路，待做", len(todo), flush=True)
    if a.dry_run or not todo:
        return
    svc = graph()
    blocked = holdout_markers(svc)
    for r in todo:
        record("traces", make_trace(r, svc, blocked))


if __name__ == "__main__":
    main()
