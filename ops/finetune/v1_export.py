"""按取材节点的连通分组切分，导出两种框架、逐条来历与部署模板分段计量。"""

import argparse
import json
import random
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime
from functools import lru_cache

import numpy as np

from .common import DS, PILOT, WORK, dump, save, sha
from .convert import Length, canonical, convert, lines
from .dedup import corpus, norm
from .screen import compact
from .v1_grade import program
from .v1_sources import OUT, V1, get


def records(stage):
    return [json.loads(p.read_text()) for p in sorted((V1 / stage).glob("*.json"))]


@lru_cache(maxsize=1)
def barred():
    return tuple({norm(q) for _, _, q in corpus()})


def contains_gold(text):
    t = norm(text)
    return any(q in t for q in barred())


def groups(items):
    parent = {}

    def root(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for r in items:
        u, *vs = r["source_ids"]
        for v in vs:
            parent[root(v)] = root(u)
    buckets = defaultdict(list)
    for r in items:
        buckets[root(r["source_ids"][0])].append(r["id"])
    return list(buckets.values())


@lru_cache(maxsize=1)
def first_training_rows():
    return json.loads((OUT / "v0_ids.json").read_text())


def split(items, frozen=None):
    if frozen is None:
        frozen = first_training_rows()
    old_side = {r["id"]: r["split"] for r in frozen}
    byid = {r["id"]: r for r in items}
    sizes = {r["id"]: len(r["tokens"]) for r in items}
    target = sum(sizes.values()) * 0.05
    target_types = Counter()
    for r in items:
        target_types[r["kind"]] += len(r["tokens"]) * 0.05
    best = None
    fixed_val = set()
    free = []
    for component in groups(items):
        sides = {old_side[k] for k in component if k in old_side}
        if len(sides) > 1:
            raise ValueError("取材连通组跨越已冻结两侧")
        if sides == {"val"}:
            fixed_val.update(component)
        elif not sides:
            free.append(component)
    for trial in range(100):
        shuffled = free.copy()
        random.Random(23000 + trial).shuffle(shuffled)
        chosen = fixed_val.copy()
        count = sum(sizes[i] for i in chosen)
        for component in shuffled:
            size = sum(sizes[i] for i in component)
            if abs(count + size - target) < abs(count - target):
                chosen.update(component)
                count += size
        counts = Counter()
        for i in chosen:
            counts[byid[i]["kind"]] += sizes[i]
        deviation = abs(count - target) * 5 + sum(
            abs(counts[k] - v) for k, v in target_types.items()
        )
        if best is None or deviation < best[0]:
            best = (deviation, chosen)
    return best[1]


class Measure(Length):
    def parts(self, row):
        r = json.loads(dump(row))
        for m in r["messages"]:
            for tc in m.get("tool_calls", []):
                tc["function"]["arguments"] = json.loads(tc["function"]["arguments"])
        rendered = self.template.render(
            **r, enable_thinking=False, add_generation_prompt=False
        )
        ids = self.tokenizer.encode(rendered, add_special_tokens=False).ids
        begin = self.tokenizer.token_to_id("<|im_start|>")
        offsets = [i for i, v in enumerate(ids) if v == begin] + [len(ids)]
        assert offsets[0] == 0 and len(offsets) == len(r["messages"]) + 1
        parts = []
        for m, a, b in zip(r["messages"], offsets[:-1], offsets[1:], strict=True):
            role = m["role"]
            if role == "tool" or (
                role == "user" and m["content"].startswith("Execution logs:")
            ):
                role = "观察"
            else:
                role = {"system": "系统", "user": "提问", "assistant": "助手"}[role]
            parts.append([role, b - a])
        return parts


def unconfirmed_plan_deadline(row):
    # 检索参数会回显规划本身。因此仅核对实际问题和观察正文。
    evidence = compact(dump([row["question"], [v["result"] for v in row["views"]]]))
    times = re.findall(
        r"(?:[0-9]+(?:\.[0-9]+)?|[一二三四五六七八九十百千]+)\s*(?:小时|分钟|个工作日)",
        row["plan"],
    )
    return any(compact(t) not in evidence for t in times)


def additional_findings(row):
    """在新增样本上复核规划与题型，查询参数自身不能作为证据。"""
    question = row["question"]
    observed = compact(dump([v["result"] for v in row["views"]]))
    evidence = compact(question) + observed
    plan = compact(row["plan"])
    findings = []
    if row["kind"] == "无答案或越界":
        last = re.split(r"[。？！?!；;，,：:]", question.rstrip("。？！?! "))[-1]
        if re.search(
            r"应当|应该|应如何|应由|应载|能否|可否|是否(?:需要|必须|合规|有权)|是否应|如何(?:补|处|办|改)|能不能|是否符合",
            last,
        ):
            findings.append("越界题实质询问一般合规要求")
    money = r"(?<![零一二三四五六七八九十百千万0-9.])([零一二三四五六七八九十百千万0-9.]+元)"
    for amount in set(re.findall(money, plan)):
        if not re.search(
            r"(?<![零一二三四五六七八九十百千万0-9.])" + re.escape(amount), evidence
        ):
            findings.append("规划添加未获支持的罚款金额：" + amount)
    if (
        "国务院安全生产监督管理部门" in plan
        and "国务院安全生产监督管理部门" not in evidence
        and "国务院应急管理部门" in observed
    ):
        findings.append("规划向错误的法定部门归责")
    for percent in re.findall(r"(?:百分之[一二三四五六七八九十百]+|[0-9]+%)", plan):
        if percent not in evidence:
            findings.append("规划添加未经支持的比例：" + percent)
    answer = row.get("answer", "")
    if "未签订安全生产管理协议或者未指定" in observed and re.search(
        r"签订安全生产管理协议[，,]?或(?:者)?指定", answer
    ):
        findings.append("将两项并行义务误作任选")
    if "交接记录" in question and "有下列" in observed and "交接记录" not in observed:
        findings.append("罚则引导段未证明题设交接记录属于列举情形")
    if "未提前30min" in observed and "应当提前30min" in answer:
        findings.append("将个案认定扩作通用检测时限")
    if (
        "无论是否" in question
        and answer.startswith("不是")
        and "并非处罚的前提" in answer
    ):
        findings.append("首句与处罚前提解释冲突")
    return findings


def collect(*, include_frozen=False):
    fixed = {r["id"] for r in first_training_rows()} if include_frozen else set()
    veto_path = OUT / "audit_veto_ids.json"
    veto = set(json.loads(veto_path.read_text())) if veto_path.exists() else set()
    system = json.loads((PILOT / "nexent_prompt.json").read_text())["system"]
    items = []
    for grade in records("grade"):
        if not grade["passed"] or (grade["id"] in veto and grade["id"] not in fixed):
            continue
        trace = get("trace", grade["id"])
        obj = trace | {k: grade[k] for k in ("answer", "format", "tokens")}
        if program(obj) or unconfirmed_plan_deadline(obj):
            continue
        if additional_findings(obj) and grade["id"] not in fixed:
            continue
        bundle = canonical(obj, obj["format"], system)
        if any(contains_gold(dump(row["messages"])) for row in bundle):
            continue
        items.append(obj)
    return items


def crosses_original_validation(row, val_nodes):
    nodes = set(row["source_ids"])
    return bool(nodes & val_nodes and nodes - val_nodes)


def release_items(candidates, frozen=None):
    if frozen is None:
        frozen = first_training_rows()
    fixed = {r["id"] for r in frozen}
    val_nodes = {n for r in frozen if r["split"] == "val" for n in r["source_ids"]}
    # 验证侧原节点只跟该侧原节点共现，避免新增多跳把旧训练和验证连接起来。
    candidates = [
        r for r in candidates if not crosses_original_validation(r, val_nodes)
    ]
    # 优先暂存越界题，保留真正需要学习的“撤走依据”题。同题两种上下文一起收放。
    size = sum(len(r["tokens"]) for r in candidates)
    missing_size = sum(len(r["tokens"]) for r in candidates if r["missing"])
    withheld = set()
    refusals = sorted(
        (r for r in candidates if r["missing"] and r["id"] not in fixed),
        key=lambda r: (r["kind"] != "无答案或越界", sha("release/" + r["id"])),
    )
    for r in refusals:
        if missing_size * 5 <= size:
            break
        withheld.add(r["id"])
        size -= len(r["tokens"])
        missing_size -= len(r["tokens"])
    return [r for r in candidates if r["id"] not in withheld]


def release_views():
    all_candidates = collect(include_frozen=True)
    all_items = release_items(all_candidates)
    veto = set(json.loads((OUT / "audit_veto_ids.json").read_text()))
    excluded = {
        r["id"]: (["抽查否决"] if r["id"] in veto else []) + additional_findings(r)
        for r in all_items
        if r["id"] in veto or additional_findings(r)
    }
    return all_candidates, all_items, excluded


def main_export():
    candidates, all_items, excluded = release_views()
    frozen = {(r["id"], r["part"]): r for r in first_training_rows()}
    if not {k for k, _ in frozen}.issubset(r["id"] for r in all_items):
        raise ValueError("冻结的旧对话有缺失，停止发布")
    val_nodes = {
        n for r in frozen.values() if r["split"] == "val" for n in r["source_ids"]
    }
    val = split(all_items)
    items = [r for r in all_items if r["id"] not in excluded]
    # 根目录是两框架可直接训练的合格成品；完整同侧视图还原第一次试训原行。
    archive = OUT / "with_v0"
    archive.mkdir(parents=True, exist_ok=True)
    audit_notes = defaultdict(list)
    for audit in sorted(OUT.glob("audit-full-*.jsonl")):
        for row in map(json.loads, audit.read_text().splitlines()):
            if not row["pass"]:
                audit_notes[row["id"]].append(row["note"])
    save(
        OUT / "v0_review_exclusions.json",
        [
            r | {"reasons": excluded[r["id"]], "逐条意见": audit_notes[r["id"]]}
            for r in frozen.values()
            if r["id"] in excluded
        ],
    )
    # 两份文件独立按旧行号置顶，第一次试训按行索引的回放可直接复用。
    first_line = {k: r["line"] for (k, part), r in frozen.items() if part == 0}
    all_items.sort(
        key=lambda r: (r["id"] not in first_line, first_line.get(r["id"], 0), r["id"])
    )
    meter = Measure(WORK / "tokenizer")
    system = json.loads((PILOT / "nexent_prompt.json").read_text())["system"]
    manifest = []
    archive_manifest = []
    sizes = []
    bytype = Counter()
    bystyle = Counter()
    total = Counter()
    for side in ("train", "val"):
        framework = {"swift": [], "factory": []}
        archive_framework = {"swift": [], "factory": []}
        nodes = set()
        for obj in all_items:
            k = obj["id"]
            if (k in val) != (side == "val"):
                continue
            grade = get("grade", k)
            if k not in excluded:
                nodes.update(obj["source_ids"])
            bundle = canonical(obj, obj["format"], system)
            for sub, (r, length) in enumerate(zip(bundle, obj["tokens"], strict=True)):
                idx = len(framework["swift"]) + 1
                for f, dataset in framework.items():
                    converted = convert(r, f)
                    original = frozen.get((k, sub))
                    if original:
                        assert (
                            side == original["split"]
                            and sha(dump(r)) == original["sha256"]
                        )
                        assert sha(dump(converted)) == original[f + "_sha256"]
                    archive_framework[f].append(converted)
                    if k not in excluded:
                        dataset.append(converted)
                archive_manifest.append(
                    {
                        "id": k,
                        "part": sub,
                        "split": side,
                        "line": len(archive_framework["swift"]),
                        "sha256": sha(dump(r)),
                        "训练有效": k not in excluded,
                    }
                )
                if k in excluded:
                    continue
                parts = meter.parts(r)
                assert sum(n for _, n in parts) == length <= 8192
                sizes.append(length)
                bytype[obj["kind"]] += 1
                bystyle[obj["format"]] += 1
                for role, n in parts:
                    total[role] += n
                manifest.append(
                    {
                        "id": k,
                        "part": sub,
                        "split": side,
                        "line": idx,
                        "kind": obj["kind"],
                        "format": obj["format"],
                        "missing": obj["missing"],
                        "source_ids": obj["source_ids"],
                        "question": obj["question"],
                        "raw_calls": [
                            {
                                "name": v["name"],
                                "args": v["args"],
                                "sha256": v["sha256"],
                            }
                            for v in obj["raw"]
                        ],
                        "distractor": obj["noise"][0]["args"],
                        "nearest": get("dedup", k)["nearest"],
                        "cosine": get("dedup", k)["cosine"],
                        "first_errors": grade["first_errors"],
                        "repaired": grade["repaired"],
                        "final_errors": grade["final_errors"],
                        "judge": grade["judge"],
                        "teacher": DS,
                        "reviewer": DS,
                        "tokens": length,
                        "parts": parts,
                        "sha256": sha(dump(r)),
                    }
                )
        save(OUT / (side + ".sources.json"), sorted(nodes))
        for f, ds in framework.items():
            lines(OUT / f"{side}.{f}.jsonl", ds)
            lines(archive / f"{side}.{f}.jsonl", archive_framework[f])
    lines(archive / "provenance.jsonl", archive_manifest)
    lines(OUT / "provenance.jsonl", manifest)
    assert not set(json.loads((OUT / "train.sources.json").read_text())) & set(
        json.loads((OUT / "val.sources.json").read_text())
    )
    save(
        OUT / "dataset_info.json",
        {
            k: {
                "file_name": side + ".factory.jsonl",
                "formatting": "sharegpt",
                "columns": {"messages": "conversations", "tools": "tools"},
            }
            for k, side in [("shenru", "train"), ("shenru_val", "val")]
        },
    )
    with sqlite3.connect(WORK / "usage.sqlite") as db:
        db.row_factory = sqlite3.Row
        ledger = [dict(r) for r in db.execute("select * from usage order by id")]
    for r in ledger:
        if r["tokens"]:
            r["tokens"] = json.loads(r["tokens"])
    lines(OUT / "usage.jsonl", ledger)
    g = records("grade")
    d = records("dedup")
    tr = records("trace")
    n = len(d)
    price = sum(r["amount"] for r in ledger if r["state"] == "已返回")
    reserved = sum(r["amount"] for r in ledger if r["state"] == "预留")
    stats = {
        "出题": n,
        "排重": dict(Counter(r["reason"] or "通过" for r in d)),
        "取证": dict(Counter(r["reason"] or "通过" for r in tr)),
        "程序初过": sum(not r["first_errors"] for r in g),
        "程序修后过": sum(not r["final_errors"] for r in g),
        "有目标作答题": len(g),
        "通过独立核对及长度题": sum(r["passed"] for r in g),
        "成品题": len(items),
        "成品对话": len(sizes),
        "训练验证": dict(Counter(r["split"] for r in manifest)),
        "题型按对话": bytype,
        "格式按对话": bystyle,
        "缺依据对话": sum(r["missing"] for r in manifest),
        "总token": sum(sizes),
        "各段token": total,
        "长度分位": {
            str(q): float(np.percentile(sizes, q)) for q in (0, 25, 50, 90, 95, 100)
        },
        "长度不超过": {str(c): sum(v <= c for v in sizes) for c in (4096, 6144, 8192)},
        "已返回请求用量折价元": price,
        "待结算预留元": reserved,
        "预算占用上界元": price + reserved,
        "已返回费用每成品对话元": price / len(sizes),
        "每成品含预留上界元": (price + reserved) / len(sizes),
        "上一轮费用元": sum(
            r["amount"] for r in ledger if not r["item"].startswith("V1")
        ),
        "本轮请求": sum(r["item"].startswith("V1") for r in ledger),
    }
    published = {r["id"] for r in items}
    qualified = {r["id"] for r in candidates}
    traces = {r["id"]: r for r in tr}
    grades = {r["id"]: r for r in g}
    veto = set(json.loads((OUT / "audit_veto_ids.json").read_text()))
    screening = []
    for row in d:
        key = row["id"]
        trace = traces.get(key, {})
        grade = grades.get(key, {})
        extra = additional_findings(trace) if grade.get("passed") else []
        if key in published:
            status = "入选"
        elif key in excluded:
            status = "原试训留档、本轮排除"
        elif key in qualified and crosses_original_validation(trace, val_nodes):
            status = "跨越原验证节点边界，暂存"
        elif key in qualified:
            status = "缺依据占比调节，暂存"
        elif key in veto:
            status = "抽查否决"
        elif extra:
            status = "规划或越界题意复核"
        else:
            status = (
                row["reason"]
                or trace.get("reason")
                or grade.get("reason")
                or ("最终程序或全文隔离复核" if grade else "断点待续")
            )
        screening.append(
            {
                "id": key,
                "source_ids": get("source", key)["source_ids"],
                "kind": get("source", key)["kind"],
                "status": status,
                "cosine": row["cosine"],
                "nearest": row["nearest"],
                "additional_errors": extra,
                "first_errors": grade.get("first_errors"),
                "final_errors": grade.get("final_errors"),
                "judge_reason": (grade.get("judge") or {}).get("reason")
                if isinstance(grade.get("judge"), dict)
                else None,
            }
        )
    lines(OUT / "screening.jsonl", screening)
    stats.update(
        {
            "逐题去向": Counter(r["status"] for r in screening),
            "候选题型": Counter(r["kind"] for r in screening),
            "隔离集": Counter(path for path, _, _ in corpus()),
            "调节前合格题": len(qualified),
            "调节前合格对话": sum(len(r["tokens"]) for r in candidates),
            "本轮已返回费用元": sum(
                r["amount"]
                for r in ledger
                if r["item"].startswith("V1") and r["state"] == "已返回"
            ),
        }
    )
    roles = defaultdict(list)
    for r in manifest:
        for role, n in r["parts"]:
            roles[role].append(n)
    stats["各角色单轮"] = {
        role: {
            "轮数": len(v),
            "中位": float(np.median(v)),
            "P95": float(np.percentile(v, 95)),
            "总token": sum(v),
        }
        for role, v in roles.items()
    }
    # 第一次试训的数据与原账同时封存，新增费用以原账最后一个请求序号为界。
    after_top_up = [r for r in ledger if r["id"] > 3075]
    returned = [r for r in after_top_up if r["state"] == "已返回"]
    billed = sum(r["amount"] for r in returned)
    starts = [datetime.fromisoformat(r["started"]).timestamp() for r in returned]
    ends = [t + r["seconds"] for t, r in zip(starts, returned, strict=True)]
    elapsed = max(ends) - min(starts) if starts else 0
    stats["充值后续作"] = {
        "起始请求序号": 3076,
        "原成品对话": len(frozen),
        "新增成品对话": sum((r["id"], r["part"]) not in frozen for r in manifest),
        "旧数据本轮排除": sum(k in excluded for k, _ in frozen),
        "新增出题": sum(int(r["id"][2:]) > 840 for r in screening),
        "新增题材": Counter(r["kind"] for r in screening if int(r["id"][2:]) > 840),
        "已返回各阶段请求": Counter(r["stage"] for r in returned),
        "请求状态": Counter(r["state"] for r in after_top_up),
        "输入token": sum(r["tokens"]["prompt_tokens"] for r in returned),
        "命中输入token": sum(
            r["tokens"].get("prompt_cache_hit_tokens", 0) for r in returned
        ),
        "输出token": sum(r["tokens"]["completion_tokens"] for r in returned),
        "已返回费用元": billed,
        "在线请求首末跨度秒": round(elapsed, 2),
        "硬停线元": 200,
    }
    save(OUT / "stats.json", stats)
    print(dump(stats))


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    main_export()
