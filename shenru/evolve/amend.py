"""法律法规“修改决定”的半自动处理：把决定里针对某部法的修改读成结构化变更，生成待确认的图谱变更集。

支持四种常见写法：
  将第八条第一款修改为：“……”            → 替换一款
  将第十一条修改为：“……”                → 替换整条
  将第四十六条中的“甲”修改为“乙”         → 条内文字替换
  删去第三十四条第一款。                  → 删除
读不懂的句子原样放进 unparsed，交给人处理，不猜。
条款的新旧版本是两个节点：旧节点的有效期截止到施行日，新节点从施行日起有效，新节点 supersedes 旧节点。
"""
from __future__ import annotations

import re
from typing import Any

from ..assets.normparse import _int2cn, cn2int
from ..store import Store

_NUM = "一二三四五六七八九十百零〇"
_SECTION = re.compile(rf"^[{_NUM}]+、对《(.+?)》作出修改")
_TARGET = rf"第([{_NUM}]+)条(?:第([{_NUM}]+)款)?"
_REPLACE = re.compile(rf"^(?:（[{_NUM}]+）)?将{_TARGET}修改为：“(.+?)”?$")
_SUBST = re.compile(rf"^(?:（[{_NUM}]+）)?将{_TARGET}中的“(.+?)”修改为“(.+?)”。?$")
_DELETE = re.compile(rf"^(?:（[{_NUM}]+）)?删去{_TARGET}。?$")


def parse_decision(text: str, law_title: str) -> dict[str, Any]:
    """从修改决定全文里取出针对 law_title 的修改。返回 {changes: [...], unparsed: [...], effective_hint: str|None}。"""
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    inside, changes, unparsed = False, [], []
    for i, ln in enumerate(lines):
        m = _SECTION.match(ln)
        if m:
            inside = m.group(1) == law_title
            continue
        if not inside or ln.startswith(("本决定", "《")):
            if ln.startswith("本决定"):
                inside = False
            continue
        if ln.startswith("“"):      # 上一处“修改为”的后续段落（多款）
            if changes and changes[-1]["action"] == "replace":
                changes[-1]["new_text"] += "\n" + ln.strip("“”")
            continue
        if (m := _SUBST.match(ln)):
            changes.append({"action": "substitute", "article": cn2int(m.group(1)),
                            "para": cn2int(m.group(2)) if m.group(2) else None, "old": m.group(3), "new": m.group(4), "source": ln})
        elif (m := _REPLACE.match(ln)):
            changes.append({"action": "replace", "article": cn2int(m.group(1)),
                            "para": cn2int(m.group(2)) if m.group(2) else None, "new_text": m.group(3).rstrip("”"), "source": ln})
        elif (m := _DELETE.match(ln)):
            changes.append({"action": "delete", "article": cn2int(m.group(1)),
                            "para": cn2int(m.group(2)) if m.group(2) else None, "source": ln})
        else:
            unparsed.append(ln)
    hint = next((ln for ln in lines if ln.startswith("本决定自")), None)
    return {"changes": changes, "unparsed": unparsed, "effective_hint": hint}


def amendment_ops(store: Store, doc_id: str, changes: list[dict[str, Any]], effective: str,
                  source_anchor: str | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """把结构化修改变成图谱操作。返回 (ops, 依据被改条款的义务编号——需要人复核其表述)。"""
    ops: list[dict[str, Any]] = []
    touched_obligations: list[str] = []
    tag = effective.replace("-", "")
    for ch in changes:
        base = f"{doc_id}#A{ch['article']}" + (f".P{ch['para']}" if ch["para"] else "")
        old = store.get_node(base)
        if old is None:
            raise KeyError(f"图谱里没有 {base}，无法应用修改：{ch['source']}")
        targets = [old] if ch["para"] or ch["action"] == "substitute" else \
                  [old] + [n for n in store.nodes("Clause") if n.node_id.startswith(base + ".")]
        for n in targets:
            ops.append({"op": "set_validity", "node_id": n.node_id, "valid_to": effective})
            touched_obligations += [e.src for e in store.edges(dst=n.node_id, rel="stated_in")]
        if ch["action"] == "delete":
            continue
        if ch["action"] == "substitute":
            if ch["old"] not in old.props.get("text", ""):
                raise ValueError(f"{base} 的现行文字里找不到“{ch['old']}”")
            new_text = old.props["text"].replace(ch["old"], ch["new"])
        else:
            new_text = ch["new_text"]
        new_id = f"{base}@{tag}"
        label = old.label.split(" ")[0] + " 第" + _int2cn(ch["article"]) + "条" + (f"第{_int2cn(ch['para'])}款" if ch["para"] else "")
        op: dict[str, Any] = {"op": "upsert_node", "node": {
            "node_id": new_id, "type": "Clause", "label": f"{label}（{effective} 起）",
            "props": old.props | {"text": new_text, "amended_by": source_anchor, "previous": base},
            "valid_from": effective, "valid_to": None, "status": "confirmed", "origin": "rule"}}
        if source_anchor:
            op["anchors"] = [{"anchor_id": source_anchor, "quote": ch["source"][:200]}]
        ops.append(op)
        ops.append({"op": "upsert_edge", "edge": {"src": new_id, "rel": "supersedes", "dst": base,
                                                  "valid_from": effective, "status": "confirmed", "origin": "rule"}})
    return ops, sorted(set(touched_obligations))
