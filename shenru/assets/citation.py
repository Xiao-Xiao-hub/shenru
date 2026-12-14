"""法规引用解析：把文书里“《××规定》第×条第×款第（×）项”这类引用，解析到图谱里**当时有效**的具体条款节点。

- 按“名称 + 日期”选版本：同一部规定的不同版本是一族（family），日期落在哪个版本的有效期就用哪个。
- 一处书名号后面可以跟多个条款（“第十一条、第十三条”），都归到同一部规定。
- 只写了“第×项”没写款的，按第一款处理（条下只有一款带列项时这是通行读法）。
- 解析不了的不猜：返回 unresolved，写明原因（规定未入库 / 该日期的版本未入库 / 条款不存在）。
"""
from __future__ import annotations

import difflib
import re
from dataclasses import asdict, dataclass
from typing import Any

from ..store import Store, valid_on
from .normparse import cn2int

_NUM = "一二三四五六七八九十百零〇0-9"
_TITLE = re.compile(r"《([^《》]{2,70})》")
_REF = re.compile(
    rf"第([{_NUM}]+)条(?:第([{_NUM}]+)款)?(?:第[（(]?([{_NUM}]+)[）)]?项)?")
_GB_REF = re.compile(r"第?\s*(\d+(?:\.\d+)+)\s*条?(?:\s*([a-z])\s*[)）])?")
_GB_APPENDIX = re.compile(r"附录\s*([A-Z])")
_STD_TITLE = re.compile(r"^((?:GBZ|GB|AQ|DB\d*)(?:/T)?\d+(?:\.\d+)?)[—–\-]\d{4}(.*)$")
_CONNECT = re.compile(r"^[、，,和及与以及\s]*$")
_CONT = re.compile(rf"[、和及]\s*(第[（(]?([{_NUM}]+)[）)]?(项|款))(?!第)")


@dataclass
class Citation:
    raw: str                 # 文书里的原写法
    law: str                 # 书名号里的名称
    node_id: str | None      # 解析到的条款节点；None = 没解析到
    doc_id: str | None
    label: str | None        # 例如 “第十九条第一款第（一）项”
    exact: bool = True       # False = 引用的款/项在图谱里没有，退到了条一级
    in_force: bool = True    # False = 按名称找到了这部规定，但它在该日期不在有效期内（可能适用行为时的规定，或日期有出入）
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _families(store: Store) -> dict[str, list[Any]]:
    fam: dict[str, list[Any]] = {}
    for d in store.nodes("Document"):
        for name in (d.props.get("aliases") or []):
            fam.setdefault(re.sub(r"\s+", "", name), []).append(d)
    return fam


def _pick_version(docs: list[Any], date: str | None) -> tuple[Any | None, bool]:
    """返回 (版本, 该日期是否在其有效期内)。日期不在任何版本的有效期内时：
    取在该日期之前最后施行的那一版（文书引用了已失效的规定），若都晚于该日期则不取。"""
    live = [d for d in docs if valid_on(d.valid_from, d.valid_to, date)]
    if live:
        return max(live, key=lambda d: d.valid_from or ""), True
    if date is None:
        return max(docs, key=lambda d: d.valid_from or "", default=None), True
    earlier = [d for d in docs if (d.valid_from or "") <= date]
    return max(earlier, key=lambda d: d.valid_from or "", default=None), False


def _match_family(law: str, fam: dict[str, list[Any]]) -> list[Any] | None:
    """按名称找规定：先精确，再容忍文书里常见的写法出入（缺“工贸企业”前缀、带年份或“原国家……”后缀、个别错字）。"""
    if law in fam:
        return fam[law]
    core = re.sub(r"[（(].*$", "", law)
    core = re.sub(r"\d{4}年?(修正|修订)?版?$", "", core)
    if core in fam:
        return fam[core]
    std = _STD_TITLE.match(law)      # 标准的全称写法：“GB 46768—2025 有限空间作业安全技术规范”
    if std:
        for cand in (std.group(2), std.group(1)):
            if cand and cand in fam:
                return fam[cand]
    scored = sorted(((difflib.SequenceMatcher(None, core, name).ratio(), name) for name in fam), reverse=True)
    if scored and scored[0][0] >= 0.85 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.05 or fam[scored[0][1]] == fam[scored[1][1]]):
        return fam[scored[0][1]]
    return None


def resolve(text: str, store: Store, date: str | None = None) -> list[Citation]:
    """解析 text 里的全部法规引用。date 是文书所述行为或决定的日期，用来选版本。"""
    fam = _families(store)
    out: list[Citation] = []
    titles = list(_TITLE.finditer(text))
    for i, m in enumerate(titles):
        law = re.sub(r"\s+", "", m.group(1))
        seg = text[m.end(): titles[i + 1].start() if i + 1 < len(titles) else len(text)]
        docs = _match_family(law, fam)
        refs = _collect_refs(seg, is_gb=bool(docs) and docs[0].props.get("kind", "").endswith("标准"))
        if not refs:
            continue        # 只提到了法规名，没有具体条款
        if not docs:
            out += [Citation(f"《{m.group(1)}》{r[0]}", law, None, None, None, False, True, "这部规定未入库") for r in refs]
            continue
        doc, in_force = _pick_version(docs, date)
        if doc is None:
            out += [Citation(f"《{m.group(1)}》{r[0]}", law, None, None, None, False, False, f"{date} 之前施行的版本未入库") for r in refs]
            continue
        doc_id = doc.node_id.removeprefix("DOC.")
        for raw, no_exact, no_fallback in refs:
            at = date if in_force else None
            node = _live_clause(store, f"{doc_id}#{no_exact}", at)
            exact = node is not None
            if node is None and no_fallback:
                node = _live_clause(store, f"{doc_id}#{no_fallback}", at)
            if node is None:
                out.append(Citation(f"《{m.group(1)}》{raw}", law, None, doc_id, None, False, in_force, "该版本里没有这一条"))
            else:
                out.append(Citation(f"《{m.group(1)}》{raw}", law, node.node_id, doc_id, node.label.split(" ", 1)[-1], exact, in_force,
                                    None if in_force else f"该规定在 {date} 不在有效期内（{doc.valid_from}—{doc.valid_to}）"))
    return out


def _live_clause(store: Store, node_id: str, date: str | None) -> Any | None:
    """条款在该日期有效的那一版（条款被修改过时，新版节点编号带 @施行日期 后缀）。"""
    cands = [n for n in store.nodes("Clause", on_date=date) if n.node_id == node_id or n.node_id.startswith(node_id + "@")]
    if date is None:      # 引用的是已失效的版本：取该版本自己的条款，不取后来修改的
        cands = [n for n in cands if n.node_id == node_id] or cands
    return max(cands, key=lambda n: n.valid_from or "", default=None)


def _collect_refs(seg: str, is_gb: bool) -> list[tuple[str, str, str | None]]:
    """从书名号后面的文字里取连续的条款引用。返回 (原写法, 精确编号, 退一级的编号)。遇到别的内容就停。"""
    refs: list[tuple[str, str, str | None]] = []
    pos = 0
    while True:
        m = _REF.search(seg, pos)
        if not m or not _CONNECT.match(seg[pos:m.start()].replace("的规定", "").replace("之规定", "")):
            if not refs and m and m.start() <= 12 and pos == 0:
                pass            # 书名号与首个条款之间允许有少量文字（如“（国家安监总局令第59号）”）
            else:
                break
        art = cn2int(m.group(1))
        para = cn2int(m.group(2)) if m.group(2) else None
        item = cn2int(m.group(3)) if m.group(3) else None
        if item is not None:
            exact, fallback = f"A{art}.P{para or 1}.I{item}", f"A{art}"
        elif para is not None:
            exact, fallback = f"A{art}.P{para}", f"A{art}"
        else:
            exact, fallback = f"A{art}", None
        refs.append((m.group(0), exact, fallback))
        pos = m.end()
        while (c := _CONT.match(seg, pos)):      # 省略写法：“第十九条第一项、第二项”“第七条第一款、第三款”
            n = cn2int(c.group(2))
            if c.group(3) == "项":
                refs.append((c.group(1), f"A{art}.P{para or 1}.I{n}", f"A{art}"))
            else:
                para = n
                refs.append((c.group(1), f"A{art}.P{n}", f"A{art}"))
            pos = c.end()
    if not refs and is_gb:
        for m in _GB_REF.finditer(seg[:40]):
            if m.group(2):          # “5.9.1 c)”：列项
                refs.append((m.group(0).strip(), f"{m.group(1)}.{m.group(2)}", m.group(1)))
            else:
                refs.append((m.group(0).strip(), m.group(1), m.group(1).rsplit(".", 1)[0]))
        for m in _GB_APPENDIX.finditer(seg[:40]):
            refs.append((m.group(0), f"附录{m.group(1)}", None))
    return refs
