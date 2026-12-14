"""依据文件层级和交叉编码分数选择证据，不维护问法或方面词表。"""
from __future__ import annotations

import os
import re
from .embed import node_text


def options(svc):
    return getattr(svc, "pack_semantic", {
        "depth": int(os.environ.get("SHENRU_RERANK_DEPTH", "60")),
        "threshold": float(os.environ.get("SHENRU_RERANK_THRESHOLD", "0.15")),
        "diversity": True, "structure": True, "cases": True,
    })


def group(pack, anchor):
    """同一直接小节为一方面；没有小节时以条为单位。"""
    article = pack._article_of(anchor)
    if article:
        parents = pack.store.edges(src=article.node_id, rel="part_of")
        parent = pack.store.get_node(parents[0].dst) if parents else None
        if parent and parent.props.get("kind") == "section":
            return parent.node_id
        return article.node_id
    return pack._article_id(anchor)


def rerank_norms(pack, question, norms, config):
    unique = {}
    for _, node in norms:
        if node.type not in ("Clause", "Obligation", "Threshold"):
            continue
        anchor = pack._anchor(node)
        if anchor not in unique:
            unique[anchor] = node
        if len(unique) >= config["depth"]:
            break
    nodes = list(unique.values())
    scores = pack.svc.reranker.scores(question, [node_text(n) if n.type != "Threshold" else
        f"{n.label} {n.props.get('key', '')} {n.props.get('value', '')} {n.props.get('unit', '')}" for n in nodes])
    ranked = sorted(zip(scores, nodes), key=lambda x: -x[0])
    if config.get("diversity"):
        first, rest, seen = [], [], set()
        for score, node in ranked:
            key = group(pack, pack._anchor(node))
            (rest if key in seen else first).append((score, node))
            seen.add(key)
        # 先让不同小节有机会进入，仍保留同节的次高分义务。
        ranked = first[:6] + sorted(first[6:] + rest, key=lambda x: -x[0])
    return ranked


def structural_sentence(pack, anchor):
    """仅沿 part_of 补直接列项和父节点总起句，不补问法推断的相邻义务。"""
    node = pack.store.get_node(anchor)
    if node is None:
        return pack._sentence(anchor)
    body = node.props.get("text", "")
    fragments = [body]
    for edge in pack.store.edges(src=anchor, rel="part_of"):
        parent = pack.store.get_node(edge.dst)
        if parent and node.props.get("kind") in ("item", "para"):
            lead = parent.props.get("text", "").split("\n")[0]
            if lead and lead not in body:
                fragments.insert(0, lead)
    # 嵌套列项也只逐层沿直接结构边遍历，避免“下列”留下空枚举。
    pending, seen = [anchor], {anchor}
    while pending:
        parent = pending.pop(0)
        for edge in pack.store.edges(dst=parent, rel="part_of"):
            child = pack.store.get_node(edge.src)
            if not child or child.node_id in seen or child.props.get("kind") not in ("item", "para"):
                continue
            seen.add(child.node_id)
            pending.append(child.node_id)
            text = child.props.get("text", "")
            if text and not any(text in s for s in fragments):
                fragments.append(text)
    return pack._sentence(anchor, "\n".join(fragments))


def semantic_cases(pack, question):
    """处罚事实和事故报告分别检索，不用违法条款引文冒充案例事实。"""
    from .pack_evidence import CaseEvidence, excerpt
    cached = getattr(pack.svc, "_pack_case_evidence", None)
    if cached is None or cached[0] != pack.store.current_version():
        cached = (pack.store.current_version(), CaseEvidence(pack.store))
        pack.svc._pack_case_evidence = cached
    evidence = cached[1]
    result = []
    for kind in ("PenaltyCase", "Incident"):
        ranked = pack.svc._rank(question, None, [kind])[:8]
        nodes = [n for _, n in ranked]
        documents = []
        for node in nodes:
            if kind == "PenaltyCase":
                documents.append(node.label+" "+excerpt(node.props.get("facts", ""), question, 220))
            else:
                passages = evidence.passages_for(node.node_id, question, budget=900, expand_aliases=False)
                documents.append(node.label+" "+" ".join(p["原文"] for p in passages))
        scores = pack.svc.reranker.scores(question, documents)
        if not scores:
            continue
        i = max(range(len(scores)), key=scores.__getitem__)
        node = nodes[i]
        card = pack._case_card(node)
        card["事实相似度"] = round(scores[i], 4)
        source_text = str(node.props.get("facts") or node.label)
        unit = re.search(r"(?:当事人|单位名称|企业名称)[：:]\s*([^，。；\n]+)", source_text)
        companies = re.findall(r"[\u4e00-\u9fffA-Za-z（）()·]{2,50}(?:有限公司|有限责任公司|合作社)", source_text)
        card["单位"] = unit.group(1) if unit else "、".join(dict.fromkeys(companies)) or "原文未单列，请结合事实及报告名称核对"
        if kind == "PenaltyCase":
            card["事实"] = excerpt(node.props.get("facts", ""), question, 850)
            card["处罚"] = excerpt(node.props.get("penalty", ""), question, 1000)
            card["违反条款编号"] = [e.dst for e in pack.store.edges(src=node.node_id, rel="violates")]
        else:
            rows = evidence.passages.get(node.node_id, [])
            # 报告内仍按事实相关性选原文，同时保留结构标注的调查原因段。
            selected = evidence.passages_for(node.node_id, question, budget=1500, expand_aliases=False)
            if rows:
                candidates = selected[:]
                cause = [r for r in rows if r.get("locator", {}).get("role") == "cause"][:2]
                for r in cause:
                    if not any(x["锚点"] == r["anchor_id"] for x in candidates):
                        candidates.append({"锚点": r["anchor_id"], "原文": excerpt(r["text"], question, 500)})
                selected = candidates
            card["事实与原因原文"] = selected
            card["受伤人数"] = node.props.get("injured")
        result.append(card)
    return sorted(result, key=lambda c: -c["事实相似度"])
