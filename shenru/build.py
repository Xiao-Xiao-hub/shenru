"""从种子和原始资料构建图谱数据库。

用法：python -m shenru.build --db data/shenru.db [--raw data/raw] [--seed data/seed]
"""
from __future__ import annotations

import argparse
import hashlib
import re
from pathlib import Path
from typing import Any

import yaml

from .assets.normparse import Clause, normalize_pdf_text, parse_gb, parse_outline, parse_statute
from .onto.load import ingest_norm, load_obligations
from .onto.schema import install_vocab
from .store import Edge, Store, configured_backend


def _read(spec: str, seed: Path, raw: Path) -> tuple[str, Path]:
    where, rel = spec.split(":", 1)
    path = (seed if where == "seed" else raw) / rel
    return path.read_text(encoding="utf-8-sig"), path


def _gb_cover(text: str) -> str:
    m = re.search(r"=+ PAGE 1\b.*?=+\n(.*?)\n=+ PAGE 2\b", text, flags=re.S)
    if not m:
        return ""
    lines = [ln.strip() for ln in m.group(1).split("\n") if ln.strip()]
    return " ".join(lines).replace("发布 ", "发布，", 1).replace("实施 ", "实施，", 1)


def build(store: Store, seed: Path, raw: Path, author: str = "build") -> dict[str, Any]:
    reg = yaml.safe_load((seed / "documents.yaml").read_text(encoding="utf-8"))["documents"]
    v = store.new_version(author, "初始构建：规范性文件与已确认义务")
    report: dict[str, Any] = {"version": v, "documents": {}, "skipped": []}
    install_vocab(store, v, str(seed / "ontology.yaml"))
    for d in reg:
        try:
            text, path = _read(d["text"], seed, raw)
        except FileNotFoundError:
            report["skipped"].append({"id": d["id"], "reason": f"找不到正文 {d['text']}"})
            continue
        if d["parser"] == "gb":
            clauses = parse_gb(normalize_pdf_text(text, running_head=d.get("running_head")), d["id"])
            cover = _gb_cover(text)
            if cover:       # 封面载有标准号、发布日期和实施日期，单独成一个锚点
                clauses.insert(0, Clause("封面", "封面", cover, "cover", title="封面"))
        elif d["parser"] == "outline":
            clauses = parse_outline(text, d["id"], d.get("outline_style", "catalogue"))
        else:
            clauses = parse_statute(text, d["id"])
        n = ingest_norm(store, v, d["id"], d["title"], clauses, kind=d["kind"],
                        effective_from=d.get("effective_from"), effective_to=d.get("effective_to"),
                        status=d.get("status", "现行"), issuer=d.get("issuer"), doc_no=d.get("doc_no"),
                        publish_date=d.get("publish_date"), source_url=d.get("source_url"),
                        sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(), path=str(path))
        doc_node = store.get_node(f"DOC.{d['id']}")
        doc_node.props = doc_node.props | {"short": d.get("short"), "scope_industries": d.get("scope_industries"),
                                           "family": d.get("family"), "aliases": d.get("aliases", [])}
        store.upsert_node(doc_node, v)
        report["documents"][d["id"]] = {"clauses": n, "obligations": 0}
    for d in reg:
        if d["id"] not in report["documents"]:
            continue
        for old in d.get("replaces", []):
            if old in report["documents"]:
                store.upsert_edge(Edge(f"DOC.{d['id']}", "supersedes", f"DOC.{old}", status="confirmed"), v)
        if d.get("obligations"):
            ids = load_obligations(store, v, seed / d["obligations"], ontology_path=str(seed / "ontology.yaml"))
            report["documents"][d["id"]]["obligations"] = len(ids)
    for d in reg:        # 法律修改决定：按决定内容生成变更集并应用，图谱因此升一版，被改条款留下新旧两个版本
        am = d.get("amends")
        if am and d["id"] in report["documents"] and am["doc"] in report["documents"]:
            from .evolve.amend import amendment_ops, parse_decision
            from .evolve.impact import apply_change_set, new_change_set
            text, _ = _read(d["text"], seed, raw)
            item = next((c.no for c in parse_outline(text, d["id"], "decision") if am["law_title"] in c.label), None)
            ops, _notes = amendment_ops(store, am["doc"], parse_decision(text, am["law_title"])["changes"],
                                        d["effective_from"], source_anchor=f"{d['id']}#{item}" if item else None)
            if ops:
                cs = new_change_set(store, d["title"], f"{d['short']}：修改《{am['law_title']}》", ops)
                report.setdefault("amendments", []).append({"decision": d["id"], "change_set": cs, "ops": len(ops),
                                                            "version": apply_change_set(store, cs, author)})
    v = store.current_version()
    pen = raw / "penalties/manifest.jsonl"
    if pen.exists():
        from .onto.cases import ingest_penalties, read_manifest
        report["penalties"] = ingest_penalties(store, v, read_manifest(pen))
    rep_dir = raw / "reports"
    if (rep_dir / "manifest.jsonl").exists():
        from .onto.incidents import ingest_reports, read_reports
        report["incidents"] = ingest_reports(store, v, *read_reports(rep_dir))
    store.db.commit()
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description="构建慎入图谱数据库")
    ap.add_argument("--db", default="data/shenru.db")
    ap.add_argument("--seed", default="data/seed")
    ap.add_argument("--raw", default="data/raw")
    ap.add_argument("--no-embed", action="store_true", help="建完库不预先算向量表（默认：向量检索可用就算好，免得第一次检索现算）")
    a = ap.parse_args()
    db = Path(a.db)
    if configured_backend() == "sqlite" and db.exists():
        raise SystemExit(f"{db} 已存在。为避免覆盖，请换一个文件名或先自行移走旧库。")
    store = Store(db)
    if store.backend_name == "opengauss" and store.has_data():
        store.close()
        raise SystemExit("SHENRU_PG_DSN 指向的 openGauss schema 已有数据，拒绝覆盖；请换用空 schema。")
    rep = build(store, Path(a.seed), Path(a.raw))
    for doc, r in rep["documents"].items():
        print(f"{doc}: 条款 {r['clauses']}，义务 {r['obligations']}")
    if "penalties" in rep:
        print(f"处罚案例：{rep['penalties']}")
    if "incidents" in rep:
        print(f"事故报告：{rep['incidents']}")
    for s in rep["skipped"]:
        print(f"跳过 {s['id']}：{s['reason']}")
    if not a.no_embed:
        from .embed import prebuild
        n = prebuild(store)
        print("向量检索不可用（未安装 embed 依赖或本机没有向量模型），未预算向量表" if n is None else f"向量表已就绪：{n} 条")


if __name__ == "__main__":
    main()
