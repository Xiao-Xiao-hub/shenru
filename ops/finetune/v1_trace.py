"""老师规划、真实检索与题内证据加工。取回指定案例后才可以作答。"""

import argparse
import copy
import random
import re
from concurrent.futures import ThreadPoolExecutor
from threading import local

from eval.e5_run import PACK_SYS, PLAN_SYS, TODAY, parse_plan
from shenru.api import Service
from shenru.embed import VectorIndex
from shenru.store import Store

from .common import DS, dump, request, sha
from .trace import SCHEMAS, msg
from .v1_sources import GRAPH, V1, get, put

_state = local()


def service(index):
    if not hasattr(_state, "svc") or _state.index is not index:
        s = Service(Store(GRAPH))
        s.today = TODAY
        s._reranker_attempted = True
        s.vectors = copy.copy(index)
        s.vectors.store = s.store
        _state.index = index
        _state.svc = s
    return _state.svc


def call(s, name, args, seq):
    result = getattr(s, name)(**args)
    return {
        "name": name,
        "args": args,
        "result": result,
        "sha256": sha(dump(result)),
        "call_id": f"call_{seq}",
    }


def ids_in(obj):
    return set(re.findall(r"【([^】]+)】", dump(obj)))


def build_one(item, index, noise):
    if (V1 / "trace" / (item + ".json")).exists() or get("dedup", item)["reason"]:
        return
    r = get("source", item)
    q = get("question", item)["question"]
    plan = (
        dump(["本次现场记录能否证实所问个案事实"])
        if r["kind"] == "无答案或越界"
        else request(
            DS, "v1规划", item, [msg("system", PLAN_SYS), msg("user", q)], 210
        )["content"]
    )
    queries = parse_plan(plan)
    trace = {
        "id": item,
        "kind": r["kind"],
        "source_ids": r["source_ids"],
        "question": q,
        "plan": plan,
        "raw": [],
        "views": [],
        "noise": [],
        "reason": "",
    }

    def reject(reason):
        trace["reason"] = reason
        return put("trace", trace)

    if not queries:
        return reject("规划格式不合格")
    s = service(index)
    kind = r["kind"]
    args = {"question": q, "queries": queries, "budget": 8500}
    if kind != "无答案或越界":
        action = request(
            DS,
            "v1工具选择",
            item,
            [msg("system", PACK_SYS), msg("user", q)],
            320,
            SCHEMAS,
        )
        fc = next(
            (
                t["function"]
                for t in action.get("tool_calls", [])
                if t["function"]["name"] == "regulation_lookup"
            ),
            None,
        )
        trace["teacher_call"] = fc
        trace["dispatch"] = (
            "老师请求，按冻结配置补入规划点和预算" if fc else "按评测器的首轮规划回退"
        )
    else:
        trace["dispatch"] = "越界题规则查证"
    original = call(s, "regulation_lookup", args, 0)
    trace["raw"].append(original)
    raw = original["result"]
    ids = r["source_ids"]
    packed = dump(raw)
    is_case = kind == "案例或事故"
    if is_case and ids[0] not in packed:
        # 用老师从公开题干提炼的查询点再查一次，不向检索器传金标编号。
        alternative = "请查这起历史案例或事故报告：" + "；".join(queries) + "。" + q
        original = call(
            s, "regulation_lookup", args | {"question": alternative, "queries": [q]}, 1
        )
        trace["raw"].append(original)
        raw = original["result"]
        packed = dump(raw)
        if ids[0] not in packed:
            return reject("两次检索均未返回指定个案")
    absent = kind == "无答案或越界" or int(sha("missing/" + item)[:8], 16) % 20 == 0
    trace["missing"] = absent
    rnd = random.Random("noise-" + item)
    distractors = [x for x in noise if x not in packed and x not in ids]
    n = call(s, "cite", {"anchor_id": rnd.choice(distractors)}, "noise")
    trace["noise"] = [n]
    points = raw.get("作答要点", {}).get("必须写", [])
    required = []
    cite_calls = []
    cards = []
    if not absent:
        if is_case:
            cards = [c for c in raw.get("相关案例", []) if c.get("编号") == ids[0]]
            relevant = [p for p in points if ids[0] in p]
            if not cards and not relevant:
                return reject("指定案例没有可读的卡片或原文")
            required = relevant[:1] if not cards else []
            if not cards and len(required[0]) > 1300:
                return reject("个案段落过长")
        else:
            # 选取命中本题材料的清单项。出题来源只用于选择已经召回的原文。
            anchors = [x for x in ids if "#" in x]
            for anchor in anchors:
                hit = next((p for p in points if "【" + anchor + "】" in p), None)
                if hit and hit not in required:
                    required.append(hit)
            if kind == "多跳":
                # 对用户明确引用的条位，或检索回执已列出的锚点，才能进一步补取。
                for anchor in anchors:
                    loc = s.store.get_anchor(anchor) or {}
                    label = str(loc.get("locator", {}).get("label", ""))
                    explicit = label and label in q
                    if anchor not in packed and not explicit:
                        return reject("多跳未定位两个依据")
                    cite_calls.append(
                        call(s, "cite", {"anchor_id": anchor}, len(cite_calls) + 2)
                    )
                if len(cite_calls) != 2 or any(
                    not c["result"].get("原文") for c in cite_calls
                ):
                    return reject("第二跳原文缺失")
            elif not required:
                # 普通题如在检索包内已有锚点，补取整条文本；否则仅用实际首命中的清单交给评审判断相关性。
                for anchor in anchors:
                    label = str(
                        (s.store.get_anchor(anchor) or {})
                        .get("locator", {})
                        .get("label", "")
                    )
                    if anchor in packed or (label and label in q):
                        cite_calls.append(call(s, "cite", {"anchor_id": anchor}, 2))
                        break
                if not cite_calls:
                    required = points[:2]
            if not (required or cite_calls):
                return reject("未命中可读依据")
    observed = {
        "作答要点": {"必须写": required, "可以补充": []},
        "其他检索结果": [n["result"]],
    }
    if cards:
        observed["相关案例"] = cards
    if cite_calls:
        observed["需补取原文"] = [c["args"]["anchor_id"] for c in cite_calls]
    trace["raw"].extend(cite_calls)
    trace["views"] = [original | {"result": observed}, *cite_calls]
    return put("trace", trace)


def run(start, stop, workers, index=None):
    s = Store(GRAPH)
    index = index or VectorIndex(s)
    index._sync()
    noise = [
        n.node_id
        for n in s.nodes("Clause")
        if not n.valid_to
        and n.props["kind"] in ("article", "para")
        and 35 < len(n.props["text"]) < 80
    ]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(
            pool.map(
                lambda i: build_one(f"V1{i:05}", index, noise), range(start, stop + 1)
            )
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--start", type=int, default=1)
    p.add_argument("--stop", type=int, default=120)
    p.add_argument("--workers", type=int, choices=range(1, 13), default=12)
    a = p.parse_args()
    run(a.start, a.stop, a.workers)
