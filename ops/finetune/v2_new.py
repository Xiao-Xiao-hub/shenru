"""三类增补题。出题进程只持有去留出材料的图谱，排重只读明确许可的四个非盲测文件。"""

import argparse
import json
import math
import random
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

import yaml

from eval.e5_run import TODAY
from shenru.api import Service
from shenru.embed import VectorIndex
from shenru.store import Store

from .common import ROOT, dump, save
from .dedup import Literal, norm, vectors
from .v1_dedup import gas_limits
from .v1_questions import QUESTION_SYS
from .v1_trace import call
from .v2_grade import OLD, D, ask, read

NAMES = ["似越界实有据", "案例深处", "临界情形"]
GUIDES = [
    "写个口语化、少见或绕弯的现场咨询，读起来像材料管不到、实际上这段条文直接规定了一项细节。交代适用场合，别在题里透露答案。",
    "只问报告深处目标段落的一项具体历史事实。问题包含可辨识的案例短名和情节，问报告实际给出的事实，不能问摘要里直接列的伤亡人数、事故日期或笼统原因。不使用真实人名。不要把答案塞进题干。",
    "给出一个恰好等于原文阈值、最低人数或正好届满的场景，题中要给出这个相等的数值。问该点应如何按条文解释。保留门槛适用对象和措辞，条文未进一步说明是否含本数时可问原文如何写，不要任意给阈值编数字。",
]
FILES = ("e2_gold.jsonl", "e5_qa.jsonl", "e5_qa_dev2.jsonl", "e5_qa_heldout.jsonl")


@lru_cache(maxsize=1)
def refs():
    rows = []
    for f in FILES:
        for l in (ROOT / "data/eval" / f).read_text(encoding="utf-8-sig").splitlines():
            r = json.loads(l)
            rows.append(
                (f, r.get("id"), r.get("question") or " ".join(r["narrative"].values()))
            )
    return rows


def materials(store):
    groups = [[], [], []]
    for n in store.nodes("Clause"):
        text = n.props.get("text", "").strip()
        if (
            n.valid_to
            or n.props.get("kind") not in ("article", "para", "clause", "item")
            or not 30 <= len(text) <= 620
        ):
            continue
        a = store.get_anchor(n.node_id)
        if not a or not re.search("应|可|须|由|方|不得|禁止|超过|不少于", text):
            continue
        obj = {
            "anchor": n.node_id,
            "source": n.node_id,
            "title": n.label,
            "focus": text,
        }
        groups[0].append(obj)
        if re.search(
            r"超过|不少于|不低于|高于|以下|以上|以内|不大于|至少|之内|不超过|届满", text
        ) and re.search(
            r"[0-9一二三四五六七八九十百]+\s*(?:个|人|名|日|天|年|小时|分钟|米|%|％|万元|月)",
            text,
        ):
            groups[2].append(obj)
    for n in store.nodes("Incident"):
        asset = "RPT-" + n.node_id.split(".")[1]
        pars = sorted(
            store.anchors_of(asset),
            key=lambda a: (
                int(re.search(r"#p(\d+)", a["anchor_id"])[1])
                if re.search(r"#p(\d+)", a["anchor_id"])
                else -1
            ),
        )
        if len(pars) < 10:
            continue
        for i, a in enumerate(pars):
            t = a["text"].strip()
            if (
                i < max(6, len(pars) // 4)
                or len(t) < 85
                or len(t) > 650
                or t.count("…") > 2
                or re.search("目\\s*录|\\.{4,}", t)
            ):
                continue
            groups[1].append(
                {
                    "anchor": a["anchor_id"],
                    "source": n.node_id,
                    "title": n.label,
                    "focus": t,
                    "section": i,
                    "sections": len(pars),
                }
            )
    for i, grp in enumerate(groups):
        random.Random(20261124 + i).shuffle(grp)
        if i == 1:  # 优先轮遍各份报告
            by = defaultdict(list)
            for x in grp:
                by[x["source"]].append(x)
            grp[:] = [
                vs[j]
                for j in range(max(map(len, by.values())))
                for vs in by.values()
                if j < len(vs)
            ]
    return groups


def generate(row):
    item = row["id"]
    p = D / "new_questions" / (item + ".json")
    if p.exists():
        return read(p)
    idx = NAMES.index(row["category"])
    result = ask(
        "v2增补出题",
        item,
        QUESTION_SYS
        + " 输出 JSON：question 独立问题，queries 为一至三条自然检索点，quote 为目标原文里能回答该题的连续短引（不得改字，不拼接）。",
        {
            "要求": GUIDES[idx],
            "文件或案例": row["title"],
            "目标段落": row["focus"],
            "变化角度": row["angle"],
        },
        420,
    )
    q = result.get("question")
    plan = result.get("queries")
    quote = result.get("quote")
    good = (
        isinstance(q, str)
        and 10 < len(q) <= 200
        and isinstance(plan, list)
        and 0 < len(plan) <= 4
        and all(isinstance(x, str) and x.strip() for x in plan)
        and isinstance(quote, str)
        and len(quote) >= 4
        and quote in row["focus"]
    )
    result = row | {
        "question": q if isinstance(q, str) else "",
        "plan": dump(plan),
        "quote": quote,
        "reason": "" if good else "出题格式或原文短引无法复核",
    }
    save(p, result)
    return result


def dedup(rows, model):
    texts = [s[2] for s in refs()]
    lit = Literal(texts)
    assert all(lit.match(q)[0] == "原题" for q in texts)
    save(
        D / "注入检查.json",
        {
            "四个非盲测文件": dict(Counter(x[0] for x in refs())),
            "注入全部拦截": len(texts),
            "片段字数": 13,
            "余弦阈值": 0.75,
        },
    )
    gases = sorted(
        yaml.safe_load((ROOT / "data/seed/obligations.gb46768.yaml").read_text())[
            "tables"
        ]["gas_alarm_mgm3"],
        key=len,
        reverse=True,
    )
    excluded = set().union(*(gas_limits(t, gases) for t in texts))
    seen = {norm(read(p)["question"]) for p in (OLD / "question").glob("*.json")}
    for p in (D / "new_dedup").glob("*.json"):
        prev = read(p)
        if not prev["reason"]:
            seen.add(norm(prev["question"]))
    refs_mat = vectors(model, texts)
    remaining = [
        r for r in rows if not (D / "new_dedup" / (r["id"] + ".json")).exists()
    ]
    for lo in range(0, len(remaining), 64):
        batch = remaining[lo : lo + 64]
        sims = vectors(model, [r["question"] or "空" for r in batch]) @ refs_mat.T
        for r, s in zip(batch, sims, strict=True):
            q = r["question"]
            n = norm(q)
            near = int(s.argmax())
            score = float(s[near])
            why = (
                r["reason"]
                or lit.match(q)[0]
                or ("余弦超过0.75" if score > 0.75 else "")
                or ("同物质报警限值" if gas_limits(q, gases) & excluded else "")
                or ("重复题干" if n in seen else "")
            )
            if not why:
                seen.add(n)
            save(
                D / "new_dedup" / (r["id"] + ".json"),
                {
                    "id": r["id"],
                    "question": q,
                    "reason": why,
                    "cosine": score,
                    "nearest": refs()[near][:2],
                },
            )


def trace(r, svc):
    item = r["id"]
    p = D / "trace" / (item + ".json")
    if p.exists():
        return
    gate = read(D / "new_dedup" / p.name)
    if gate["reason"]:
        return
    q = r["question"]
    queries = json.loads(r["plan"])
    target = r["anchor"]
    iscase = r["category"] == NAMES[1]
    query = call(
        svc, "regulation_lookup", {"question": q, "queries": queries, "budget": 8500}, 0
    )
    packed = dump(query["result"])
    # 在检索命中的文档内按题干、检索点匹配段落。段落金标仅判定命中，不参与检索排序。
    asset = target.split("#")[0]
    hit = r["source"] in packed if iscase else asset in packed
    if not hit:
        return

    def grams(s):
        s = norm(s)
        return {s[i : i + 2] for i in range(len(s) - 1)}

    qs = grams(q + "".join(queries))
    pars = svc.store.anchors_of(asset)
    rank = sorted(
        pars,
        key=lambda a: (
            len(qs & grams(a["text"] + " " + str(a["locator"].get("label", ""))))
            / max(3, math.sqrt(len(a["text"])))
        ),
        reverse=True,
    )
    selected = [a["anchor_id"] for a in rank[:8]]
    if target not in packed and target not in selected:
        return
    c = call(svc, "cite", {"anchor_id": target}, 1)
    if r["quote"] not in c["result"].get("原文", ""):
        return
    obs = {"需补取原文": [target], "作答要点": {"必须写": [], "可以补充": []}}
    raw = [query, c]
    if iscase:
        cards = [
            x
            for x in query["result"].get("相关案例", [])
            if x.get("编号") == r["source"]
        ]
        if not cards:
            return
        brief = {
            k: v
            for k, v in cards[0].items()
            if k in ("编号", "标题", "日期", "地区", "空间类型", "死亡人数", "受伤人数")
        }
        if r["quote"] in dump(brief):
            return
        ordered = sorted(
            pars,
            key=lambda a: (
                int(a["anchor_id"].split("#p")[-1])
                if re.fullmatch(r".+#p\d+", a["anchor_id"])
                else -1
            ),
        )
        pos = next(i for i, a in enumerate(ordered) if a["anchor_id"] == target)
        window = []
        chars = 0
        for a in reversed(ordered[:pos]):
            if chars >= 680:
                break
            if not a["text"] or len(a["text"]) > 600:
                continue
            window.append({"锚点": a["anchor_id"], "原文": a["text"]})
            chars += len(a["text"])
        if chars < 400:
            return
        obs["相关案例"] = [brief | {"相邻正文": list(reversed(window))}]
    row = {
        "id": item,
        "category": r["category"],
        "origin": item,
        "kind": "案例或事故"
        if iscase
        else "罚则"
        if "罚款" in r["focus"]
        else "条款或数值",
        "source_ids": [r["source"]],
        "missing": False,
        "plan": r["plan"],
        "question": q,
        "raw": raw,
        "views": [query | {"result": obs}, c],
        "noise": [],
        "filter": gate,
        "focus": target,
        "quote": r["quote"],
        "retrieval_rank": selected.index(target) + 1 if target in selected else None,
    }
    save(p, row)


def main():
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--start", type=int, default=0)
    a.add_argument("--stop", type=int, required=True)
    a.add_argument("--categories", nargs="+", type=int, default=[0, 1, 2])
    args = a.parse_args()
    svc = Service(Store(D / "synthesis.db"))
    svc.today = TODAY
    svc._reranker_attempted = True
    vi = VectorIndex(svc.store)
    vi._sync()
    svc.vectors = vi
    pools = materials(svc.store)
    work = []
    for i in args.categories:
        for j in range(args.start, args.stop):
            group = pools[i]
            if i == 2 and j >= 1000:
                technical = [
                    x
                    for x in pools[0]
                    if re.search(
                        r"(?:不少于|不应少于|不低于|不应超过|不得超过|至少|至多|以上|以下|之日起|至少每|每.{0,3}[年月]|内进行|之内)",
                        x["focus"],
                    )
                    and re.search(
                        r"(?:[0-9]+(?:\.[0-9]+)?|[一二三四五六七八九十百]+)\s*(?:个工作日|个学时|学时|工作日|小时|分钟|日|天|年|个月|名|人|个|m|mL|mg|s|米|％|%)",
                        x["focus"],
                        re.IGNORECASE,
                    )
                    and "罚款" not in x["focus"]
                ]
                group = technical + pools[2]
            src = group[j % len(group)]
            if i == 2 and j >= 400:
                src = src | {
                    "title": src["title"]
                    + "（逐字选取本条中带比较词的一个门槛，结合所列角度创作全新且独立的具体现场，不许将没有人数下限的义务改写成人数题）"
                }
            if i == 2 and j >= 1000:
                matches = list(
                    re.finditer(
                        r"(?:[0-9]+(?:\.[0-9]+)?|[一二三四五六七八九十百]+)\s*(?:个工作日|工作日|学时|小时|分钟|万元|个月|年|日|人|个|m|米)",
                        src["focus"],
                        re.IGNORECASE,
                    )
                )
                if not matches:
                    continue
                v = matches[(j // len(group)) % len(matches)]
                src = src | {
                    "title": src["title"]
                    + "。本题指定等号情形：现场实际数值恰为「"
                    + v[0]
                    + "」，题干必须出现这个数值。设置具体情境，直接问落在这个数值边界如何处理。只可使用与原文同一个量，勿把条款号、处罚幅度当成事实持续时间。"
                }
            work.append(
                src
                | {
                    "id": f"N{i}-{j:04}",
                    "category": NAMES[i],
                    "angle": ["班前咨询", "复查资料", "内部培训", "核实同事的说法"][
                        (j // len(group) + j) % 4
                    ]
                    + (
                        f"；以{['受检单位', '一线工人', '管理人员', '新任负责人', '执法复核人员', '培训师', '安全员'][j % 7]}身份查证{['同事说法', '整改通知', '一张培训讲义', '金额或日期记录', '现场填表'][j % 5]}。让问题描述现场真实数值恰好等于条文门槛，勿复用以原文如何写为模板的题干。"
                        if j >= 400
                        else ""
                    ),
                }
            )
    with ThreadPoolExecutor(max_workers=24) as ex:
        rows = list(ex.map(generate, work))
    dedup(rows, vi.model)
    for j, r in enumerate(rows):
        trace(r, svc)
        if j % 80 == 0:
            print("完成增补取证检查", j, flush=True)


if __name__ == "__main__":
    main()
