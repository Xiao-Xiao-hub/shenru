"""混入真实 cite 条文；缺依据只保留无关条文。加工记录与原始工具回执分存。"""

import random

from eval.e5_run import PACK_SYS

from .common import active, dump, parse, record, request, rows, sha
from .trace import SCHEMAS, graph, msg

REFUSAL = "工具未给出回答这个问题所需的依据，建议补查相关原文。"


def messages(q, calls):
    convo = [msg("system", PACK_SYS), msg("user", q)]
    for c in calls:
        tc = {
            "type": "function",
            "id": c["call_id"],
            "function": {"name": c["name"], "arguments": dump(c["args"])},
        }
        convo += [
            msg("assistant", "") | {"tool_calls": [tc]},
            msg("tool", dump(c["result"])) | {"tool_call_id": c["call_id"]},
        ]
    return convo


def main():
    a = parse(__doc__, online=True)
    todo = [r for r in rows("traces") if not r["reason"] and active(a, r, "raft")]
    print("干扰条款2条，缺依据目标15%，待加工", len(todo), flush=True)
    if a.dry_run or not todo:
        return
    svc = graph()
    clauses = [
        n
        for n in svc.store.nodes("Clause")
        if not n.valid_to
        and n.props.get("kind") in ("article", "para")
        and 30 < len(n.props.get("text", "")) < 280
    ]
    for r in todo:
        randomizer = random.Random("RAFT:" + r["id"])
        original = dump(r["calls"])
        pool = [
            n
            for n in clauses
            if n.node_id not in original and n.props["text"] not in original
        ]
        noise = []
        for n in randomizer.sample(pool, 2):
            result = svc.cite(n.node_id)
            noise.append(
                {"anchor": n.node_id, "result": result, "sha256": sha(dump(result))}
            )
        missing = r["index"] % 20 in (0, 7, 17)
        calls = [dict(c) for c in r["calls"]]
        if missing:
            calls = calls[:1]
            view = {
                "检索结果": [n["result"] for n in noise],
                "作答要点": {"必须写": [], "可以补充": []},
            }
        else:
            raw = calls[0]["result"]
            # 原包中的卡片、清单常重复同一段原文。加工视图保留全部必须写（含引句与锚点）
            # 和真实干扰条款，原始8500字符包在 traces 保持完整。
            view = {
                "作答要点": {"必须写": raw["作答要点"]["必须写"], "可以补充": []},
                "其他检索结果": [n["result"] for n in noise],
            }
        calls[0] = calls[0] | {"result": view}
        if not missing and r["kind"] == "多跳" and len(calls) == 1:
            # 第二跳沿真实义务的罚则边补取原文。
            ob = svc.store.get_node(r["source_ids"][0])
            anchor = ob.props["doc"] + "#" + ob.props["penalty"]
            result = svc.cite(anchor)
            calls.append(
                {
                    "name": "cite",
                    "args": {"anchor_id": anchor},
                    "result": result,
                    "call_id": "second_cite",
                    "sha256": sha(dump(result)),
                }
            )
        convo = messages(r["question"], calls)
        answer = (
            REFUSAL
            if missing
            else request(r["teacher"], "加工后作答", r["id"], convo, 2048, SCHEMAS).get(
                "content"
            )
        )
        if not missing:
            # 独立编辑轮，保留上面的真实首次回答；整项照录使检查可重复。
            editor = "只根据材料改写初稿。首句直接回答问题，随后逐条原样复制必须写正文（可省略【锚点】）。不用序号，不加题外知识；数值、条款、金额和比较词逐字保留。只输出修订后的正文。"
            payload = {
                "问题": r["question"],
                "必须写": [
                    p
                    for c in calls
                    for p in c["result"].get("作答要点", {}).get("必须写", [])
                ],
                "初稿": answer,
            }
            answer = request(
                r["teacher"],
                "清单核对",
                r["id"],
                [msg("system", editor), msg("user", dump(payload))],
                3072,
            ).get("content", "")
        record(
            "raft",
            {k: v for k, v in r.items() if k not in ("calls", "original_answer")}
            | {
                "noise": noise,
                "missing": missing,
                "views": calls,
                "answer": answer or "",
                "original_sha256": sha(original),
            },
        )


if __name__ == "__main__":
    main()
