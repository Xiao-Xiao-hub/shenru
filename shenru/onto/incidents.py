"""案例层入图谱：事故（Incident）及调查认定（Finding）。

事故调查报告是长文档。这里先做“结构优先”的确定性处理：
  1. 按报告自身的章节标题切分，认出“事故经过 / 原因 / 存在问题 / 责任认定 / 整改措施”等部分，逐段登记锚点；
  2. 从“原因”“存在问题”部分逐段取出调查认定，按关键词标上管理环节（候选，待小模型复核或人工确认）；
  3. 报告里明确引用的法规条款，用引用解析器落到事故发生时有效的条款节点；
  4. 从标题和事故经过里按词表识别空间类型、作业活动、气体、是否盲目施救。
规则标注的环节是候选（status=candidate）；与小模型一致或经人确认后才转为已确认。
"""
from __future__ import annotations

import hashlib

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from ..assets.citation import resolve
from ..store import Edge, Node, Store
from .schema import load, tag_findings

_H1 = re.compile(r"^(?:#+\s*)?([一二三四五六七八九十]+)[、.．]\s*(.{2,40})$")
_H2 = re.compile(r"^(?:#+\s*)?[（(]([一二三四五六七八九十]+)[）)]\s*(.{2,60})$")
# 有的报告把“直接原因 / 间接原因”写成第三级小标题（如“1．直接原因”），同样当作二级标题处理
_H3 = re.compile(r"^(?:#+\s*)?[（(]?(\d+)[）).．、]?\s*((?:直接|间接|主要|次要|管理|根本)原因|(?:安全)?管理(?:方面)?(?:存在的?问题|情况)|存在的?(?:主要)?问题)[:：]?$")
_BOLD = re.compile(r"\*\*|__")
# 段首是监管部门或政府 → 监管问题，不归到企业的管理环节
_REGULATOR = re.compile(r"^.{0,22}(应急管理局|安监|安全生产监督管理|住房和城乡建设|住建|城管|城市管理|水务局|市场监督|生态环境|农业农村|街道办|人民政府|镇政府|乡政府|区政府|县政府|市政府|管委会|党委|党工委|监管部门|主管部门|执法大队|派出所)")
ROLES = [  # 标题关键词 → 部分的角色（先匹配先得）
    ("problems", ("存在的主要问题", "存在问题", "存在的问题", "主要问题", "暴露", "管理情况")),
    ("responsibility", ("责任", "处理建议", "处理意见")),
    ("measures", ("整改", "防范", "教训", "建议")),
    ("cause", ("原因", "性质")),
    ("narrative", ("经过", "发生情况")),
    ("rescue", ("应急处置", "救援", "抢险")),
    ("basic", ("基本情况", "概况", "有关情况")),
]
GASES = ["硫化氢", "一氧化碳", "二氧化碳", "氮气", "甲烷", "沼气", "氨", "氩气", "磷化氢", "氯气", "苯"]
_BLIND = re.compile(r"盲目(施救|救援|救人|下井|进入|下池)")


def role_of(title: str) -> str:
    for role, kws in ROLES:
        if any(k in title for k in kws):
            return role
    return "other"


def sectionize(text: str) -> list[dict[str, Any]]:
    """把报告切成段落，每段带所在的一、二级标题和角色。二级标题（如“（一）直接原因”）的角色优先于一级。"""
    out: list[dict[str, Any]] = []
    h1 = h2 = ""
    r1 = r2 = "other"
    for ln in _dewrap(text):
        m1, m2 = _H1.match(ln), _H2.match(ln) or _H3.match(ln)
        if m1 and len(ln) <= 44 and not ln.endswith(("。", "；")):
            h1, r1, h2, r2 = m1.group(2), role_of(m1.group(2)), "", "other"
            continue
        if m2 and len(ln) <= 64 and not ln.endswith("。"):
            h2 = m2.group(2)
            r2 = role_of(h2)
            continue
        role = r2 if r2 not in ("other",) and r1 in ("cause", "problems", "other", "narrative", "basic", "rescue") else r1
        if r1 == "cause" and r2 in ("responsibility", "measures"):
            role = "cause"
        out.append({"i": len(out), "h1": h1, "h2": h2, "role": role, "text": ln.lstrip("#").strip()})
    return out


_END = ("。", "；", "：", ":", "！", "？", "”", "）", ")", "|")


def _dewrap(text: str) -> list[str]:
    """合并 PDF 折行：上一行没有以句末标点结束、且这一行不是标题或表格行时，接到上一行后面。"""
    lines: list[str] = []
    for raw in text.split("\n"):
        ln = _BOLD.sub("", raw).strip()
        if not ln or ln.startswith("!["):
            continue
        is_head = bool(_H1.match(ln) or _H2.match(ln) or _H3.match(ln)) or ln.startswith(("#", "|"))
        if lines and not is_head and len(lines[-1]) >= 18 and not lines[-1].endswith(_END) \
                and not lines[-1].startswith(("#", "|")) and not (_H1.match(lines[-1]) or _H2.match(lines[-1]) or _H3.match(lines[-1])):
            lines[-1] += ln
        else:
            lines.append(ln)
    return lines


def _vocab_hit(text: str, items: list[dict[str, Any]]) -> list[str]:
    return [k for k, _ in _vocab_score(text, items).most_common()]


def _vocab_score(text: str, items: list[dict[str, Any]], weight: float = 1.0) -> Counter[str]:
    c: Counter[str] = Counter()
    for it in items:
        for name in dict.fromkeys([it["name"], *(it.get("aliases") or [])]):
            n = text.count(name)
            if n:
                c[it["name"]] += n * weight
        for name in it.get("weak") or []:
            n = text.count(name)
            if n:
                c[it["name"]] += n * weight * 0.2
    return c


def extract(row: dict[str, Any], text: str, use_manifest: bool = True) -> dict[str, Any]:
    """规则抽取一份报告：属性、调查认定（带候选环节）、明确引用的条款原文片段。"""
    onto = load()
    paras = sectionize(text)
    title = row.get("title") or ""
    narrative = " ".join(p["text"] for p in paras if p["role"] in ("narrative", "basic") or not p["h1"])[:6000]
    head = title + " " + narrative
    # 空间类型、气体：标题和“直接原因”里的说法最可靠，事故经过次之；其余部分（基本情况、整改建议）常提到无关的设施和气体
    direct = " ".join(p["text"] for p in paras if p["role"] == "cause" and "直接" in p["h2"])
    if not direct:
        direct = " ".join(p["text"] for p in paras if p["role"] == "cause")[:1500]
    story = " ".join(p["text"] for p in paras if p["role"] == "narrative")[:4000]
    score = _vocab_score(title, onto["space_types"], 5) + _vocab_score(direct, onto["space_types"], 3) \
        + _vocab_score(story, onto["space_types"], 1)
    spaces = [k for k, _ in score.most_common()] or _vocab_hit(narrative, onto["space_types"])
    gas_core = [g for g in GASES if g in title or g in direct]
    has_cause = any(p["role"] in ("cause", "problems") for p in paras)
    findings = []
    for p in paras:
        # 认定来自“原因 / 存在问题”部分；责任认定部分里对企业和人员的认定也收。
        # 整份报告没识别出原因部分时（标题体例特殊），退到全文里带“没做到”语气的段落。
        if not (p["role"] in ("cause", "problems", "responsibility") or (not has_cause and p["role"] == "other")) \
                or len(p["text"]) < 12:
            continue
        party = "监管部门" if _REGULATOR.match(p["text"]) else None
        tags = {} if party else tag_findings(p["text"])
        if not tags and not (party and p["role"] != "other"):
            continue
        kind = "监管问题" if party else "直接原因" if "直接" in p["h2"] else "间接原因" if "间接" in p["h2"] else "管理问题"
        findings.append({"para": p["i"], "text": p["text"], "cause_kind": kind, "elements": sorted(tags),
                         "evidence": {k: v[:2] for k, v in tags.items()},
                         # 原因部分的认定最可靠；责任认定部分和退到全文的，可信度低一档
                         "confidence": 0.7 if p["role"] in ("cause", "problems") else 0.5})
    cite_text = "\n".join(p["text"] for p in paras if p["role"] in ("cause", "problems", "responsibility"))
    whole = " ".join(p["text"] for p in paras)
    return {
        "paras": paras, "findings": findings, "cite_text": cite_text,
        "space_type": spaces[0] if spaces else None,
        "activity": _vocab_hit(head, onto["activities"])[:3],
        "gas": list(dict.fromkeys(gas_core + [g for g in GASES if story.count(g) >= 2]))[:4],
        "blind_rescue": True if _BLIND.search(whole) else (row.get("blind_rescue") if use_manifest else None),
    }


def ingest_reports(store: Store, version: int, rows: list[dict[str, Any]], texts: dict[str, str]) -> dict[str, int]:
    stats = {"incidents": 0, "findings": 0, "citations": 0, "resolved": 0}
    onto = load()
    for s in onto["space_types"]:
        store.upsert_node(Node(f"SPACE.{s['name']}", "SpaceType", s["name"], {"typical_hazards": s.get("typical_hazards", []),
                                                                             "aliases": s.get("aliases", [])}, status="confirmed"), version)
    for r in rows:
        text = texts.get(r["id"])
        if not text:
            continue
        x = extract(r, text)
        iid, asset_id, date = f"INC.{r['id']}", f"RPT-{r['id']}", r.get("incident_date")
        store.put_asset(asset_id, "事故调查报告" if r.get("report_kind") != "评估报告" else "事故评估报告", r.get("title") or r["id"],
                        issuer=r.get("issuer"), publish_date=r.get("publish_date"), source_url=r.get("url"),
                        # 校验值取所读的报告正文文本（不是原始 PDF 的字节），路径相对原始资料目录
                        sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(), path=f"reports/{r['id']}/text.md",
                        meta={"region": r.get("region"), "source_type": r.get("source_type")})
        for p in x["paras"]:
            store.put_anchor(f"{asset_id}#p{p['i']}", asset_id, "para", p["text"],
                             {"label": " / ".join(t for t in (p["h1"], p["h2"]) if t) or "正文", "role": p["role"]})
        store.upsert_node(Node(iid, "Incident", (r.get("title") or r["id"])[:70], {
            "date": date, "region": r.get("region"), "industry": r.get("industry"), "is_gongmao": r.get("is_gongmao"),
            "space_type": x["space_type"], "space_raw": r.get("space_type"), "activity": x["activity"], "gas": x["gas"],
            "hazard": r.get("hazard"), "deaths": r.get("deaths"), "injured": r.get("injured"), "severity": r.get("severity"),
            "blind_rescue": x["blind_rescue"], "report_kind": r.get("report_kind"),
        }, status="confirmed", origin="extracted"), version)
        store.add_provenance(iid, f"{asset_id}#p0", r.get("title") or "")
        if x["space_type"]:
            store.upsert_edge(Edge(iid, "occurred_in", f"SPACE.{x['space_type']}", status="confirmed", origin="rule"), version)
        for n, f in enumerate(x["findings"]):
            fid = f"FND.{r['id']}.{n + 1}"
            store.upsert_node(Node(fid, "Finding", f["text"][:60], {"text": f["text"], "cause_kind": f["cause_kind"], "evidence": f.get("evidence", {})},
                                   status="candidate", origin="rule", confidence=f["confidence"]), version)
            store.add_provenance(fid, f"{asset_id}#p{f['para']}", f["text"][:200])
            store.upsert_edge(Edge(iid, "has_finding", fid, status="confirmed", origin="rule"), version)
            for el in f["elements"]:
                store.upsert_edge(Edge(fid, "about", f"CE.{el}", status="candidate", origin="rule", confidence=f["confidence"]), version)
            stats["findings"] += 1
        seen: set[str] = set()
        for c in resolve(x["cite_text"], store, date):
            stats["citations"] += 1
            if c.node_id and c.node_id not in seen:
                seen.add(c.node_id)
                stats["resolved"] += 1
                store.upsert_edge(Edge(iid, "violates", c.node_id, {"quote": c.raw, "in_force": c.in_force, "context": "调查报告引用"},
                                       status="confirmed", origin="extracted"), version)
        stats["incidents"] += 1
    return stats


def read_reports(raw_reports: Path) -> tuple[list[dict[str, Any]], dict[str, str]]:
    rows = [json.loads(ln) for ln in (raw_reports / "manifest.jsonl").read_text(encoding="utf-8-sig").splitlines() if ln.strip()]
    texts = {}
    for r in rows:
        f = raw_reports / r["id"] / "text.md"
        if f.exists():
            texts[r["id"]] = f.read_text(encoding="utf-8-sig")
    return rows, texts


def similar_incidents(store: Store, elements: list[str], space_type: str | None = None, limit: int = 3) -> list[dict[str, Any]]:
    """找暴露过同类问题的事故：调查认定落在给定管理环节上的事故，同类空间优先、伤亡重的优先。"""
    hits: dict[str, list[tuple[str, str]]] = {}
    for el in elements:
        for e in store.edges(dst=f"CE.{el}", rel="about"):
            if e.src.startswith("FND.") and e.status != "rejected":
                inc = "INC." + e.src.split(".")[1]
                hits.setdefault(inc, []).append((el, e.src))
    scored = []
    for inc, fs in hits.items():
        n = store.get_node(inc)
        if n is None:
            continue
        same = bool(space_type) and n.props.get("space_type") == space_type
        scored.append((same, len({el for el, _ in fs}), n.props.get("deaths") or 0, n, fs))
    scored.sort(key=lambda t: (-t[0], -t[1], -t[2]))
    out = []
    for same, _, _, n, fs in scored[:limit]:
        # 一起事故里可能有多条认定落在这些环节上：取最可靠的一条（已确认 > 原因部分 > 责任认定部分），并只引用说到该环节的那一句
        cands = [(el, store.get_node(fid)) for el, fid in fs]
        el, f = max(((el, x) for el, x in cands if x), key=lambda t: (t[1].status == "confirmed", t[1].confidence or 0,
                                                                       t[1].props.get("cause_kind") != "监管问题"), default=(None, None))
        prov = store.provenance(f.node_id) if f else []
        out.append({"事故": n.node_id, "名称": n.label, "日期": n.props.get("date"), "空间类型": n.props.get("space_type"),
                    "死亡": n.props.get("deaths"), "同类空间": same, "涉及环节": el, "调查认定": _sentence_about(f, el) if f else "",
                    "出处": prov[0]["anchor_id"] if prov else None, "状态": "待确认" if f and f.status == "candidate" else "已确认"})
    return out


def _sentence_about(f: Node, element: str | None) -> str:
    """认定原文里说到该环节的那一句（按抽取时记下的命中片段定位）；定位不到就取开头。"""
    text = re.sub(r"\s+", "", f.props.get("text") or "")
    for snippet in (f.props.get("evidence") or {}).get(element or "", []):
        i = text.find(snippet)
        if i >= 0:
            start = max(text.rfind("。", 0, i), text.rfind("；", 0, i)) + 1
            ends = [x for x in (text.find("。", i), text.find("；", i)) if x >= 0]
            return text[start: (min(ends) + 1) if ends else len(text)][:200]
    return text[:160]
