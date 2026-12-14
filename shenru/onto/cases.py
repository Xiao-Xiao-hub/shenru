"""案例层入图谱：行政处罚（PenaltyCase）。事故（Incident）见 incidents.py。

处罚文书里政府已经把“事实”和“违反的条款”“处罚依据”配好了；入图谱时用引用解析器把它们落到
**行为发生时有效**的具体条款节点上。解析不了的引用原样保留在节点属性里，不丢、不猜。
"""
from __future__ import annotations

import hashlib

import json
import re
from pathlib import Path
from typing import Any

from ..assets.citation import resolve
from ..store import Edge, Node, Store

_DATE = re.compile(r"(20\d{2})年(\d{1,2})月(\d{1,2})日")


def act_date(row: dict[str, Any]) -> tuple[str | None, str]:
    """行为（检查发现）日期：优先取事实里写的第一个日期，其次处罚决定日期，再次公开日期。"""
    m = _DATE.search(row.get("facts") or "")
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}", "facts"
    if row.get("decision_date"):
        return row["decision_date"], "decision"
    return row.get("publish_date"), "publish"


def read_manifest(path: str | Path) -> list[dict[str, Any]]:
    return [json.loads(ln) for ln in Path(path).read_text(encoding="utf-8-sig").splitlines() if ln.strip()]


def ingest_penalties(store: Store, version: int, rows: list[dict[str, Any]], *, status: str = "confirmed") -> dict[str, int]:
    stats = {"cases": 0, "citations": 0, "resolved": 0, "not_in_force": 0}
    for r in rows:
        pid = f"PC.{r['id']}"
        date, date_source = act_date(r)
        asset_id = f"PEN-{r['id']}"
        store.put_asset(asset_id, "处罚文书", r.get("title") or r["id"], issuer=r.get("issuer"), doc_no=r.get("decision_no"),
                        publish_date=r.get("publish_date"), source_url=r.get("url"),
                        # 校验值取入库的那段事实文字（整理后的登记行），路径指到登记表里的这一行
                        sha256=hashlib.sha256((r.get("facts") or "").encode("utf-8")).hexdigest(),
                        path=f"penalties/manifest.jsonl#{r['id']}",
                        meta={"source_type": r.get("source_type"), "segment": r.get("segment")})
        store.put_anchor(f"{asset_id}#facts", asset_id, "para", r.get("facts") or "", {"label": "违法事实"})
        unresolved: list[dict[str, Any]] = []
        edges: list[Edge] = []
        for key, rel in (("violated_clauses", "violates"), ("penalty_basis", "cites_basis")):
            for c in r.get(key) or []:
                stats["citations"] += 1
                got = resolve(f"《{c.get('law', '')}》{c.get('article', '')}", store, date)
                if not got or not got[0].node_id:
                    unresolved.append({"rel": rel, "law": c.get("law"), "article": c.get("article"),
                                       "reason": got[0].reason if got else "没识别出条款写法"})
                    continue
                g = got[0]
                stats["resolved"] += 1
                stats["not_in_force"] += (not g.in_force)
                edges.append(Edge(pid, rel, g.node_id, {"quote": c.get("quote") or g.raw, "exact": g.exact, "in_force": g.in_force},
                                  status=status, origin="extracted"))
        store.upsert_node(Node(pid, "PenaltyCase", (r.get("title") or r["id"])[:60], {
            "date": date, "date_source": date_source, "region": r.get("province_for_statistics") or r.get("region"),
            "industry": r.get("industry"), "facts": r.get("facts"), "penalty": r.get("penalty"),
            "amount_yuan": r.get("amount_yuan"), "unresolved": unresolved,
        }, status=status, origin="extracted"), version)
        for e in edges:
            store.upsert_edge(e, version)
        store.add_provenance(pid, f"{asset_id}#facts", (r.get("facts") or "")[:200])
        stats["cases"] += 1
    return stats
