"""以实际 ms-swift 编码筛选、按取材节点切分并发布。全程仅加载分词器。"""

import itertools
import re
from collections import Counter, defaultdict
from functools import lru_cache

from .common import dump, save, sha
from .convert import convert, lines
from .dedup import norm
from .v1_export import additional_findings, split, unconfirmed_plan_deadline
from .v1_grade import style
from .v2_format import bundles
from .v2_grade import OUT, D, read
from .v2_new import NAMES, refs


@lru_cache(maxsize=1)
def encoder():
    from swift import get_model_processor, get_template

    from . import v2_swift  # noqa: F401  注册本次部署的参数渲染。

    _, proc = get_model_processor(
        str(D / "tokenizer"),
        model_type="qwen3_5",
        load_model=False,
        download_model=False,
    )
    template = get_template(
        proc,
        template_type="qwen3_5",
        enable_thinking=True,
        preserve_thinking=False,
        add_non_thinking_prefix=True,
        loss_scale="default+ignore_empty_think",
        max_length=65536,
    )
    template.set_mode("train")
    return template, proc.tokenizer


def product(row, attempt, form):
    for b in bundles(row, attempt, form):
        planning = len(b["messages"]) == 3
        sw = convert(b, "swift")
        sw["chat_template_kwargs"] = {"enable_thinking": not planning}
        yield sw, convert(b, "factory"), planning


def metrics(sw, note):
    template, tok = encoder()
    enc = template.encode(sw)
    ids = enc["input_ids"]
    labels = enc["labels"]
    start = tok.convert_tokens_to_ids("<|im_start|>")
    boundaries = [i for i, x in enumerate(ids) if x == start] + [len(ids)]
    spans = Counter()
    for a, b in itertools.pairwise(boundaries):
        head = tok.decode(ids[a : min(a + 14, b)])
        role = (
            "助手"
            if head.startswith("<|im_start|>assistant")
            else "系统"
            if head.startswith("<|im_start|>system")
            else "工具观察"
            if ("Execution logs:" in head or "<tool_response>" in head)
            else "提问"
        )
        spans[role] += b - a
    assert sum(spans.values()) == len(ids)
    n = len(tok.encode(note, add_special_tokens=False)) if note else 0
    return {
        "tokens": len(ids),
        "loss": sum(x != -100 for x in labels),
        "parts": dict(spans),
        "note_tokens": n,
        "note_chars": len(note),
    }


def acceptable_boundary(row, a):
    proof = D / "边界核实" / (row["id"] + ".json")
    if not proof.exists() or not read(proof)["passed"]:
        return False
    text = a["answer"]
    observed = row["views"][-1]["result"]["原文"]
    if not re.search(r"含本数|含当日|包括本数|含当年|含届满|含当天", observed):
        if not re.search(
            r"(?:未|没有|无).{0,18}(?:界定|明确|说明|释义|规定|解释|列明|进一步)", text
        ):
            return False
        if re.search(
            r"(?:属于|符合|已经达到|不属于|应认定为).{0,14}(?:这一档|该档|罚款档|此档|下限)",
            text[:65],
        ):
            return False
    return True


def collect():
    forbidden = {norm(x[2]) for x in refs()}
    rejected = Counter()
    candidates = []
    veto_path = OUT / "audit_veto.json"
    veto = set(read(veto_path)) if veto_path.exists() else set()
    for p in sorted((D / "grade").glob("*.json")):
        g = read(p)
        if not g["passed"] or g["id"] in veto:
            continue
        r = read(D / "trace" / p.name)
        a = g["attempts"][-1]
        if r["category"] == "无答案或越界":
            proof = D / "真实越界" / p.name
            if not proof.exists() or not read(proof)["passed"]:
                rejected["问题未证实为个案缺证"] += 1
                continue
        if r["category"] == "临界情形" and not acceptable_boundary(r, a):
            rejected["临界措辞需更审慎"] += 1
            continue
        if r["category"] == "案例深处" and re.search(
            "是否|是不是|这样认定|对不对|对吗|有无", r["question"]
        ):
            rejected["案例题干已陈述待核实事实"] += 1
            continue
        if not r["missing"] and r["kind"] == "罚则":
            primary = " ".join(
                v["result"].get("原文", "")
                + " ".join(v["result"].get("作答要点", {}).get("必须写", []))
                for v in r["views"]
            )
            if (
                "有下列" in primary
                and not re.search("（[一二三四五六七八九十]+）", primary)
                and re.search("某|检查发现|本案|该企业", r["question"])
                and not re.search("所列|列举|所指|所述|所规定|这项所列", r["question"])
            ):
                rejected["罚则仅有引导句无法确认具体行为"] += 1
                continue
        if additional_findings(
            r | {"answer": a["answer"]}
        ) or unconfirmed_plan_deadline(r):
            rejected["第一轮发布复核"] += 1
            continue
        form = "Nexent" if r["category"] in ("恢复依据", "撤依据") else style(r["id"])
        signature = sha("v2.1" + dump([a["note"], a["answer"], r["views"], form]))
        fp = D / "lengths" / (r["id"] + ".json")
        cache = read(fp) if fp.exists() else {}
        if cache.get("signature") != signature:
            measured = []
            for sw, _, planning in product(r, a, form):
                payload = norm(dump(sw["messages"]))
                if any(x in payload for x in forbidden):
                    measured = []
                    break
                measured.append(metrics(sw, "" if planning else a["note"]))
            cache = {"signature": signature, "measured": measured}
            save(fp, cache)
        measured = cache["measured"]
        if not measured or max(x["tokens"] for x in measured) > 8192:
            rejected["全文命中或长度超限"] += 1
            continue
        candidates.append(
            {
                "id": r["id"],
                "kind": r["kind"],
                "origin": r["origin"],
                "category": r["category"],
                "source_ids": r["source_ids"],
                "form": form,
                "tokens": [x["tokens"] for x in measured],
                "metrics": measured,
            }
        )
    return candidates, rejected


def pick(items):
    by = defaultdict(list)
    for r in sorted(items, key=lambda r: sha("发布/" + r["id"])):
        by[r["category"]].append(r)
    kept = by["普通"] + by["恢复依据"]
    restored = {r["id"] for r in by["恢复依据"]}
    paired = [r for r in by["撤依据"] if r["origin"] in restored][:40]
    kept += paired
    for cat, limit in zip(NAMES, (150, 100, 60)):
        by_source = defaultdict(list)
        for r in by[cat]:
            by_source[r["source_ids"][0]].append(r)
        spread = [
            v[i]
            for i in range(max(map(len, by_source.values()), default=0))
            for v in by_source.values()
            if len(v) > i
        ]
        kept += spread[:limit]
    dialogues = sum(len(r["tokens"]) for r in kept)
    missing = len(paired)
    for r in by["无答案或越界"]:
        n = len(r["tokens"])
        if (missing + n) / (dialogues + n) > 0.1 or (
            missing - len(paired)
        ) / dialogues >= 0.08:
            break
        kept.append(r)
        dialogues += n
        missing += n
    return sorted(kept, key=lambda r: r["id"])


def main():
    items, rejected = collect()
    items = pick(items)
    val = split(items, frozen=[])
    OUT.mkdir(exist_ok=True, parents=True)
    prov = []
    sources = {}
    attempts = []
    for side in ("train", "val"):
        sws = []
        lfs = []
        nodes = set()
        for item in items:
            if (item["id"] in val) != (side == "val"):
                continue
            r = read(D / "trace" / (item["id"] + ".json"))
            g = read(D / "grade" / (r["id"] + ".json"))
            a = g["attempts"][-1]
            nodes.update(r["source_ids"])
            for j, (sw, lf, planning) in enumerate(product(r, a, item["form"])):
                sws.append(sw)
                lfs.append(lf)
                prov.append(
                    dict(
                        id=r["id"],
                        origin=r["origin"],
                        split=side,
                        line=len(sws),
                        category=r["category"],
                        kind=r["kind"],
                        format=item["form"],
                        part="规划" if planning else "作答",
                        source_ids=r["source_ids"],
                        question=r["question"],
                        missing=r["missing"],
                        **item["metrics"][j],
                        raw_sha256=[x["sha256"] for x in r["raw"]],
                        view_sha256=[sha(dump(x["result"])) for x in r["views"]],
                        focus=r.get("focus"),
                        cosine=r["filter"].get("cosine"),
                        attempts=len(g["attempts"]),
                        checks={
                            k: a["judge"][k]
                            for k in (
                                "aligned",
                                "supported",
                                "standalone",
                                "answered",
                                "complete",
                                "clean_refusal",
                                "category_ok",
                                "note_grounded",
                            )
                        },
                        facts=a["judge"]["facts"],
                        swift_sha256=sha(dump(sw)),
                        factory_sha256=sha(dump(lf)),
                    )
                )
        lines(OUT / (side + ".swift.jsonl"), sws)
        lines(OUT / (side + ".factory.jsonl"), lfs)
        sources[side] = nodes
        save(OUT / (side + ".sources.json"), sorted(nodes))
    assert not sources["train"] & sources["val"]
    lines(OUT / "provenance.jsonl", prov)
    (OUT / "dataset_info.json").write_bytes(
        (OUT.parent / "v1c/dataset_info.json").read_bytes()
    )
    for p in sorted((D / "grade").glob("*.json")):
        g = read(p)
        r = read(D / "trace" / p.name)
        attempts.append(
            {
                "id": g["id"],
                "category": r["category"],
                "aligned": [a["judge"].get("aligned") is True for a in g["attempts"]],
                "passed": g["passed"],
                "errors": [[(e[:95]) for e in a["errors"]] for a in g["attempts"]],
            }
        )
    lines(OUT / "screening.jsonl", attempts)
    save(
        OUT / "stats.json",
        {
            "题数": len(items),
            "对话": len(prov),
            "分集": dict(Counter(x["split"] for x in prov)),
            "按题分类": dict(Counter(x["category"] for x in items)),
            "按对话分类": dict(Counter(x["category"] for x in prov)),
            "格式": dict(Counter(x["format"] for x in prov)),
            "题型": dict(Counter(x["kind"] for x in prov)),
            "发布复核剔除": dict(rejected),
        },
    )
    print(read(OUT / "stats.json"), flush=True)


if __name__ == "__main__":
    main()
