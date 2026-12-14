"""从本体定义和图谱库生成《领域图谱/本体设计文档》的 Markdown（决赛要求提交：Schema 定义、
实体/关系/属性清单、行业标准映射说明、版本更新机制）。文档里的清单和数字都直接取自
ontology.yaml 和图谱库，不手写，避免文档与实现不一致。

用法：python -m shenru.onto.docgen --db data/shenru.db --out docs/领域图谱与本体设计.md
"""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from ..store import Store, scope_text
from .schema import load


def generate(store: Store) -> str:
    o = load()
    all_nodes = store.nodes()
    all_edges = store.edges()
    nodes = Counter(n.type for n in all_nodes)
    edges = Counter(e.rel for e in all_edges)
    status = Counter((n.type, n.status) for n in all_nodes)
    docs = sorted(store.nodes("Document"), key=lambda d: (d.props.get("family") or "", d.valid_from or ""))
    L: list[str] = []
    w = L.append
    w("# 慎入 · 领域图谱与本体设计\n")
    w("> 本文件由 `python -m shenru.onto.docgen` 从本体定义（`data/seed/ontology.yaml`）和图谱库生成，清单与数字和实现保持一致。\n")
    w(f"图谱当前为第 {store.current_version()} 版，共 {sum(nodes.values())} 个节点、{sum(edges.values())} 条关系。\n")

    w("## 1. 设计思路\n")
    w("图谱分三层，用“管理环节”把三层对齐：\n")
    w("- **规范层**：规定“应该怎样”。法律、规章、国家标准逐条入图谱（条款即原文锚点），再从条款整理出可核查的“义务”和数值界限。")
    w("- **概念层**：受控词表。管理环节、责任主体、空间类型、危险因素、作业活动、记录类型。")
    w("- **案例层**：现实里“发生了什么”。登记行政处罚、事故及调查认定；可解析的引用连接到条款，保留时效标记。\n")
    w("义务与调查认定通过管理环节关联。违法认定还结合条文匹配、历史案例投票与运行时的新旧条款对齐。\n")

    w("## 2. Schema：类\n")
    w("| 类 | 层 | 含义 | 属性（含可选项） | 当前数量 |\n|---|---|---|---|---:|")
    for name, c in o["classes"].items():
        count = nodes[name] or ("0（规划）" if c.get("planned") else "0（本库未装入）")
        props = sorted(set(c.get("props", [])) | {k for n in all_nodes if n.type == name for k in n.props})
        w(f"| `{name}` | {c['layer']} | {c['desc']} | {'、'.join(props) or '—'} | {count} |")
    w("")
    w("## 3. Schema：关系\n")
    w("| 关系 | 起点 → 终点 | 含义 | 属性（含可选项） | 当前数量 |\n|---|---|---|---|---:|")
    for name, r in o["relations"].items():
        f = r["from"] if isinstance(r["from"], str) else " / ".join(r["from"])
        t = r["to"] if isinstance(r["to"], str) else " / ".join(r["to"])
        empty = "运行时计算" if name == "corresponds_to" else "规划" if r.get("planned") else "本库无实例"
        count = edges[name] or f"0（{empty}）"
        props = sorted(set(r.get("props", [])) | {k for e in all_edges if e.rel == name for k in e.props})
        w(f"| `{name}` | {f} → {t} | {r['desc']} | {'、'.join(props) or '—'} | {count} |")
    w("")
    w("### 3.1 一条作业核查结论的五个环节\n")
    w("| 环节 | 从哪里查 | 如何核对 |\n|---|---|---|")
    w("| 材料上的一格 | 作业事实与资产锚点 | 从结论明细取本次用到的锚点，回到文件、表格和单元格；字段可缺出处。 |")
    w("| 义务 | 结论与依赖台账 | 结论登记义务编号、依赖的图谱节点和事实路径。`requires_record` 从义务指向记录类型，具体材料另查锚点。 |")
    w("| 条款原文 | 图边与锚点 | 从义务沿 `stated_in` 到条款，用同编号的锚点取原文。 |")
    w("| 阈值 | 图边、运行时查表与台账 | 从义务沿 `has_threshold` 到表项，按出处打开附录 C 的表 C.1。引擎按日期查表，本次实际读取的表项才登记为依赖；表达式内的常数不生成表项。 |")
    w("| 相似事故 | 运行时查询 | 由管理环节反查调查认定的 `about` 边，按同类空间、命中环节数和死亡人数排序，再取认定的原文锚点。阈值到事故没有直接边。 |\n")
    w("查看端与 `explain` 分列义务引用和本次使用的阈值；两种新边都可用 `kg_path` 查询。"
      "边继承义务的状态、来源和有效期；`basis` 记录种子字段，出处表按边编号保存义务条款的锚点和引文。\n")
    w("### 3.2 种子能确定的证据范围\n")
    thresholds = [e for e in all_edges if e.rel == "has_threshold"]
    records = [e for e in all_edges if e.rel == "requires_record"]
    w(f"{len({e.src for e in thresholds})} 条义务通过 `check` 或 `applies_when` 的表名、键引用 "
      f"{len({e.dst for e in thresholds})} 个阈值节点。其余表项可查数值，种子没有给出这些表项的义务引用。\n")
    w("| 表 | 义务引用的键 | 当前没有义务引用的键 |\n|---|---|---|")
    used = {e.dst for e in thresholds}
    by_table: dict[tuple[str, str], list] = {}
    for n in all_nodes:
        if n.type == "Threshold" and n.props.get("table"):
            by_table.setdefault((n.props["doc"], n.props["table"]), []).append(n)
    for (doc, table), items in sorted(by_table.items()):
        linked = [str(n.props["key"]) for n in items if n.node_id in used]
        unlinked = [str(n.props["key"]) for n in items if n.node_id not in used]
        w(f"| {doc} · `{table}` | {'、'.join(linked) or '—'} | {'、'.join(unlinked) or '—'} |")
    w("")
    explicit = sum(bool(n.props.get("record")) for n in all_nodes if n.type == "Obligation")
    w(f"{len({e.src for e in records})} 条义务有记录类型边。单列 `record` 的义务有 {explicit} 条。"
      "其余按核查字段和勾选声明与词表的对应建边。边的字段依据区分 `check` 和 `claim`；勾选声明单独出现时仍须查佐证。"
      "适用条件只决定是否核查。\n")
    w("| 文件 | 义务（条款号与后缀） | 无法唯一对应记录类型的核查字段或原因 |\n|---|---|---|")
    for n in all_nodes:
        if n.type != "Obligation":
            continue
        missing = n.props.get("unmapped_record_fields", [])
        if not n.props.get("check") or missing:
            doc = n.props.get("doc", "")
            reason = "核查表达式为空，适用时须现场核验" if not n.props.get("check") else "、".join(missing)
            w(f"| {doc} | {n.node_id.removeprefix('OB.' + doc + '.')} | {reason} |")
    w("")
    w("表中部分义务另有可确定的记录类型。作业情境字段没有独立的记录类型；设备参数可能来自台账、检验报告或现场检查，"
      "只有词表能区分到具体记录的字段才连边。告知牌图片只能证明牌面内容；是否已经设置告知牌（`site.board`）以现场记录核对。\n")
    w("## 4. 公共字段与可选出处\n")
    for k, v in o["common"].items():
        w(f"- `{k}`：{v}")
    w("")

    w("## 5. 受控词表与行业标准映射\n")
    w("### 5.1 管理环节（ControlElement）\n")
    w("管理环节取自 GB 46768—2025 第 4—7 章的条目结构，并与 13 号令的条文对应。std 列是映射依据。\n")
    w("| 环节 | GB 46768—2025 | 13 号令 | 该环节下的义务数 | 该环节下的处罚案例数 |\n|---|---|---|---:|---:|")
    ob_by_el = Counter(e.dst.removeprefix("CE.") for e in store.edges(rel="about") if e.src.startswith("OB."))
    pen_by_el: Counter[str] = Counter()
    ob_el = {e.src: e.dst.removeprefix("CE.") for e in store.edges(rel="about") if e.src.startswith("OB.")}
    clause_el: dict[str, set[str]] = {}
    for e in store.edges(rel="stated_in"):
        clause_el.setdefault(e.dst.split("@")[0], set()).add(ob_el.get(e.src, ""))
    for e in store.edges(rel="violates"):
        if e.src.startswith("PC."):
            art = e.dst.split("#")[0] + "#" + e.dst.split("#")[1].split(".")[0]
            for c, els in clause_el.items():
                if c == e.dst or c.startswith(art + ".") or c == art:
                    for el in els:
                        pen_by_el[el] += 1
                    break
    for e in o["control_elements"]:
        std = e.get("std", {})
        w(f"| {e['name']} | {'、'.join(std.get('GB', [])) or '—'} | {'、'.join(x.replace('A', '第').replace('.P', '条第') + ('款' if '.P' in x else '条') for x in std.get('13', [])) or '—'} "
          f"| {ob_by_el.get(e['name'], 0)} | {pen_by_el.get(e['name'], 0)} |")
    w("")
    w("### 5.2 责任主体（Role）\n")
    w("| 主体 | 标准依据 | 别名 |\n|---|---|---|")
    for r in o["roles"]:
        w(f"| {r['name']} | {r.get('std', '—')} | {'、'.join(r.get('aliases', [])) or '—'} |")
    w("")
    w("### 5.3 记录类型（RecordType）——证据从哪来\n")
    w("GB 46768 第 8 章“证实方法”规定了每类要求用什么记录来证明；附录 A—G 给出了表单示例。多个记录类型可共用同一事实段落；能细分的字段前缀列在末列。\n")
    w("| 记录 | 国标表单 | 作业事实段落 | 字段前缀 | 引用义务数 |\n|---|---|---|---|---:|")
    record_counts = Counter(e.dst for e in records)
    for r in o["record_types"]:
        paths = "整个段落"
        if "fact_paths" in r:
            paths = "、".join(r["fact_paths"]) or "仅显式指定记录名"
        rid = f"RT.{r['name']}"
        count = record_counts[rid] if store.get_node(rid) else "0（仅词表）"
        w(f"| {r['name']} | {r.get('form', '—')} | `{r['fact_section']}` | {paths} | {count} |")
    w("")
    w("### 5.4 空间类型、危险因素、作业活动\n")
    w("| 空间类型 | 别名 | 典型危险因素 |\n|---|---|---|")
    for s in o["space_types"]:
        w(f"| {s['name']} | {'、'.join(s.get('aliases', [])) or '—'} | {'、'.join(s.get('typical_hazards', []))} |")
    w("")
    w("危险因素：" + "、".join(o["hazards"]) + "。\n")
    w("| 作业活动 | 别名 | 作业中可能缺氧或浓度突升（GB 46768 6.2.4 d）|\n|---|---|---|")
    for a in o["activities"]:
        w(f"| {a['name']} | {'、'.join(a.get('aliases', [])) or '—'} | {'是' if a.get('gas_risk_during') else '—'} |")
    w("")

    w("## 6. 已入图谱的规范性文件\n")
    w("| 文件 | 类别 | 文号 | 生效 | 失效 | 条款节点 | 义务 | 适用行业限制 |\n|---|---|---|---|---|---:|---:|---|")
    clause_by_doc = Counter(n.node_id.split("#")[0] for n in store.nodes("Clause"))
    ob_by_doc = Counter(n.props.get("doc") for n in store.nodes("Obligation"))
    for d in docs:
        did = d.node_id.removeprefix("DOC.")
        scope = "仅 " + "、".join(d.props["scope_industries"]) if d.props.get("scope_industries") else (
            "不含 " + "、".join(scope_text(d.props["scope_excluded"])) if d.props.get("scope_excluded") else "—")
        w(f"| {d.label} | {d.props.get('kind')} | {d.props.get('doc_no') or '—'} | {d.valid_from or '—'} | {d.valid_to or '现行'} "
          f"| {clause_by_doc.get(did, 0)} | {ob_by_doc.get(did, 0)} | {scope} |")
    w("")
    w("## 7. 知识的状态\n")
    w("| 类 | 已确认 | 待确认 | 已驳回 |\n|---|---:|---:|---:|")
    for t in o["classes"]:
        if nodes.get(t):
            w(f"| `{t}` | {status.get((t, 'confirmed'), 0)} | {status.get((t, 'candidate'), 0)} | {status.get((t, 'rejected'), 0)} |")
    w("")

    w("## 8. 版本更新机制\n")
    w("**两条时间轴。** 有效期（`valid_from / valid_to`）记录一条知识在现实中何时生效、何时失效；图谱版本（`added_in / removed_in`）"
      "记录我们的图谱何时加入、何时替换了它。前者回答“某天该适用哪条规定”，后者回答“我们当时知道什么、结论是依据哪一版知识作出的”。\n")
    w("**从不原地修改。** 改一个节点 = 旧行标记被哪一版替换、新行以新的修订号加入。任何历史版本都能原样查回，两个版本之间能列出差异。\n")
    w("**条款修订产生新节点。** 法律修改某一款时，旧条款节点的有效期截止到施行日，新条款节点（编号带 `@施行日期`）从施行日起有效，"
      "新节点 `supersedes` 旧节点。按日期检索、引用解析都会自动落到当时有效的那一版。\n")
    w("**先提出、后确认。** 一切改动先落成“变更集”（待确认），可以预览影响；有权限的人确认后才生成新版本。来源有三种："
      "新文件入库（规则解析 + 小模型抽取的候选）、法律修改决定（半自动解析）、会话中的用户纠错。\n")
    w("**只重算受影响的结论。** 每个结论登记了它依赖的节点和事实。新版本生成后，比较版本差异 → 查依赖台账 → 只重算依赖了被改节点的结论；"
      "只调整有效期且不触及作业日期的，不重算；新增的义务只对适用的作业新增结论。\n")
    w("| 版本 | 时间 | 作者 | 说明 |\n|---:|---|---|---|")
    import time as _t
    for v in store.versions():
        w(f"| {v['version']} | {_t.strftime('%Y-%m-%d %H:%M', _t.localtime(v['created_at']))} | {v['author']} | {v['summary']} |")
    w("")
    return "\n".join(L)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="data/shenru.db")
    ap.add_argument("--out", default="docs/领域图谱与本体设计.md")
    a = ap.parse_args()
    Path(a.out).write_text(generate(Store(a.db)), encoding="utf-8")
    print(f"已生成 {a.out}")


if __name__ == "__main__":
    main()
