"""把规范性文件和义务清单装进图谱。

节点编号约定：
  DOC.<doc>                 文件版本
  <doc>#<条款号>            条款（同时也是锚点编号）
  OB.<doc>.<条款号>[.后缀]   义务
  TH.<doc>.<表名>.<键>       阈值
  CE.<环节> / ROLE.<主体>    管理环节 / 责任主体
"""
from __future__ import annotations

import ast
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml

from ..assets.normparse import Clause, parse_gb, parse_statute
from ..store import Edge, Node, Store
from .schema import load


def ingest_norm(store: Store, version: int, doc_id: str, title: str, clauses: list[Clause], *,
                kind: str, effective_from: str | None, effective_to: str | None = None,
                status: str = "现行", **asset_fields: Any) -> int:
    """登记一份规范性文件：资产、逐条锚点、Document 与 Clause 节点。返回条款数。"""
    store.put_asset(doc_id, kind, title, effective_from=effective_from, effective_to=effective_to,
                    status=status, **asset_fields)
    doc_node = f"DOC.{doc_id}"
    store.upsert_node(Node(doc_node, "Document", title, {"kind": kind, "doc_no": asset_fields.get("doc_no")},
                           effective_from, effective_to, "confirmed", "rule"), version)
    for c in clauses:
        aid = c.anchor(doc_id)
        store.put_anchor(aid, doc_id, c.kind, c.text, {"no": c.no, "label": c.label, "title": c.title},
                         parent=f"{doc_id}#{c.parent}" if c.parent else None)
        store.upsert_node(Node(aid, "Clause", f"{title} {c.label}", {"no": c.no, "kind": c.kind, "title": c.title,
                                                                    "text": c.text},
                               effective_from, effective_to, "confirmed", "rule"), version)
        store.upsert_edge(Edge(aid, "part_of", f"{doc_id}#{c.parent}" if c.parent else doc_node,
                               valid_from=effective_from, valid_to=effective_to, status="confirmed"), version)
        store.add_provenance(aid, aid, c.text[:200])
    return len(clauses)


def ingest_gb_text(store: Store, version: int, doc_id: str, title: str, text: str, **kw: Any) -> int:
    return ingest_norm(store, version, doc_id, title, parse_gb(text, doc_id), kind="国家标准", **kw)


def ingest_statute_text(store: Store, version: int, doc_id: str, title: str, text: str, *,
                        kind: str = "规章", **kw: Any) -> int:
    return ingest_norm(store, version, doc_id, title, parse_statute(text, doc_id), kind=kind, **kw)


def obligation_id(doc: str, ob: dict[str, Any]) -> str:
    suffix = f".{ob['id_suffix']}" if ob.get("id_suffix") else ""
    return f"OB.{doc}.{ob['clause']}{suffix}"


def expression_refs(expr: str) -> tuple[set[str], set[tuple[str, str]]]:
    """提取事实路径与字面量阈值引用。量词的第二个参数本身是一个表达式。"""
    paths: set[str] = set()
    limits: set[tuple[str, str]] = set()

    def visit(node: ast.AST) -> None:
        if isinstance(node, ast.Attribute):
            paths.add(ast.unparse(node))
            return
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            args = node.args
            if node.func.id == "limit" and len(args) == 2:
                if all(isinstance(arg, ast.Constant) and isinstance(arg.value, str) for arg in args):
                    limits.add((args[0].value, args[1].value))
            if node.func.id in {"all_of", "any_of", "count"} and len(args) == 2:
                predicate = args[1]
                if isinstance(predicate, ast.Constant) and isinstance(predicate.value, str):
                    visit(ast.parse(predicate.value, mode="eval").body)
        for child in ast.iter_child_nodes(node):
            visit(child)

    if expr:
        visit(ast.parse(expr.strip(), mode="eval").body)
    return paths, limits


def record_index(records: list[dict]) -> dict[str, set[str]]:
    index: dict[str, set[str]] = defaultdict(set)
    for record in records:
        for prefix in record.get("fact_paths", [record["fact_section"]]):
            index[prefix].add(record["name"])
    return index


def evidence_refs(ob: dict, records: dict, index: dict[str, set[str]],
                  tables: dict) -> tuple[dict[tuple[str, str], set[str]], set[str]]:
    """仅连接唯一匹配的记录和本文件明确引用的表项，保留每条边的推导依据。"""
    refs: dict[tuple[str, str], set[str]] = defaultdict(set)
    unresolved: set[str] = set()
    for field in ("applies_when", "check", "claim"):
        paths, limits = expression_refs(ob.get(field) or "")
        for table, key in limits:
            base_table = table.replace("enterprise_alarm_", "gas_alarm_")
            if key in tables.get(base_table, {}):
                refs["has_threshold", f"TH.{ob['doc']}.{base_table}.{key}"].add(f"{field}: {table}.{key}")
        if field == "applies_when":
            continue  # 适用条件本身不能证明履行了这条义务
        for path in paths:
            prefix = path
            while prefix and prefix not in index:
                prefix = prefix.rpartition(".")[0]
            names = index.get(prefix, set())
            if len(names) == 1:
                refs["requires_record", "RT." + next(iter(names))].add(f"{field}: {path}")
            else:
                unresolved.add(path)
    explicit = ob.get("record") or []
    for name in [explicit] if isinstance(explicit, str) else explicit:
        if name in records:
            refs["requires_record", "RT." + name].add(f"record: {name}")
        else:
            unresolved.add(f"record: {name}")
    return refs, unresolved


def load_obligations(store: Store, version: int, path: str | Path, *, status: str = "confirmed",
                     origin: str = "human", ontology_path: str | None = None) -> list[str]:
    """装入一份义务清单（YAML）。义务的有效期沿用文件的生效、失效日期。返回义务节点编号。"""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    doc = data["doc"]
    vf, vt = data.get("effective_from"), data.get("effective_to")
    doc_node = store.get_node(f"DOC.{doc}")
    if doc_node is None:
        raise ValueError(f"请先登记文件 {doc} 再装入它的义务")
    doc_node.props = doc_node.props | {"scope_excluded": data.get("scope_excluded", []), "derive": data.get("derive", [])}
    if "scope_members" in data:
        doc_node.props["scope_members"] = data["scope_members"]
    store.upsert_node(doc_node, version)

    threshold_sources = {}
    for table, rows in (data.get("tables") or {}).items():
        source = (data.get("table_sources") or {}).get(table)
        anchor = f"{doc}#{source}" if source else None
        if anchor and store.get_anchor(anchor) is None:
            raise ValueError(f"阈值表 {table} 引用的锚点 {anchor} 不存在")
        for key, value in rows.items():
            tid = f"TH.{doc}.{table}.{key}"
            store.upsert_node(Node(tid, "Threshold", f"{key} {table}",
                                   {"table": table, "key": key, "value": value, "doc": doc},
                                   vf, vt, status, origin), version)
            if anchor:
                store.add_provenance(tid, anchor)
                threshold_sources[tid] = anchor

    vocab = load(ontology_path)["record_types"]
    records = {r["name"]: r for r in vocab}
    index = record_index(vocab)
    ids: list[str] = []
    for ob in data["obligations"]:
        oid = obligation_id(doc, ob)
        clause_node = f"{doc}#{ob['clause']}"
        if store.get_node(clause_node) is None:
            raise ValueError(f"义务 {oid} 指向的条款 {clause_node} 不在图谱里")
        props = {k: ob.get(k) for k in ("clause", "subject", "modality", "phase", "element", "summary",
                                         "applies_when", "check", "claim", "verify", "severity", "kind", "penalty")}
        props["doc"] = doc
        if ob.get("record"):
            props["record"] = ob["record"]
        refs, unmapped = evidence_refs(props, records, index, data.get("tables") or {})
        if unmapped:
            props["unmapped_record_fields"] = sorted(unmapped)
        store.upsert_node(Node(oid, "Obligation", ob["summary"], props, vf, vt, status, origin), version)
        for rel, dst, typ in (("stated_in", clause_node, None), ("about", f"CE.{ob['element']}", "ControlElement"),
                              ("binds", f"ROLE.{ob['subject']}", "Role")):
            if typ and store.get_node(dst) is None:
                store.upsert_node(Node(dst, typ, dst.split(".", 1)[1], status="confirmed", origin="rule"), version)
            store.upsert_edge(Edge(oid, rel, dst, valid_from=vf, valid_to=vt, status=status, origin=origin), version)
        if ob.get("penalty"):
            store.upsert_edge(Edge(oid, "penalized_by", f"{doc}#{ob['penalty']}", valid_from=vf, valid_to=vt,
                                   status=status, origin=origin), version)
        quote = (store.get_anchor(clause_node) or {}).get("text", "")[:200]
        store.add_provenance(oid, clause_node, quote)
        for previous in store.edges(src=oid):
            if previous.rel in {"requires_record", "has_threshold"} and "basis" in previous.props:
                if (previous.rel, previous.dst) not in refs:
                    store.remove_edge(previous.edge_id, version)
        for (rel, dst), basis in sorted(refs.items()):
            if rel == "requires_record" and store.get_node(dst) is None:
                name = dst.removeprefix("RT.")
                record_props = {k: v for k, v in records[name].items() if k != "name"}
                store.upsert_node(Node(dst, "RecordType", name, record_props, status="confirmed", origin="rule"), version)
            edge = Edge(oid, rel, dst, {"basis": sorted(basis)}, vf, vt, status, origin)
            store.upsert_edge(edge, version)
            store.add_provenance(edge.edge_id, clause_node, quote)
            if dst in threshold_sources:
                store.add_provenance(edge.edge_id, threshold_sources[dst])
        ids.append(oid)
    return ids
