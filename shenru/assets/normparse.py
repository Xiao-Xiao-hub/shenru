"""规范性文件的结构解析：不用模型，把文本确定性地切成“条款”并给每一级一个锚点。

支持两种体例：
- 国标体例（GB/T 1.1）：章 4、条 4.1 / 4.1.1、列项 a) 和 1)、附录 A。
- 法规体例：第×章、第×条、款（条内自然段）、项（（一）（二）…）。

输出的每个 Clause 都有 no（编号）、label（给人读的名称）、text、parent，
锚点为 f"{doc_id}#{no}"，例如 GB46768-2025#5.9.1.a、MEM13-2023#A8.P1.I3。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

CN_NUM = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def cn2int(s: str) -> int:
    """中文数字转整数，支持到千位：十二、二十、一百零三、三十五。"""
    s = s.strip()
    if s.isdigit():
        return int(s)
    total, cur = 0, 0
    for ch in s:
        if ch in CN_NUM:
            cur = CN_NUM[ch]
        elif ch == "十":
            total += (cur or 1) * 10
            cur = 0
        elif ch == "百":
            total += (cur or 1) * 100
            cur = 0
        elif ch == "千":
            total += (cur or 1) * 1000
            cur = 0
        else:
            raise ValueError(f"不是中文数字: {s!r}")
    return total + cur


@dataclass
class Clause:
    no: str
    label: str
    text: str
    kind: str  # chapter / section / clause / item / appendix / article / para
    parent: str | None = None
    title: str | None = None
    children: list[str] = field(default_factory=list)

    def anchor(self, doc_id: str) -> str:
        return f"{doc_id}#{self.no}"


# ---------------------------------------------------------------- 国标体例

_PAGE_MARK = re.compile(r"^=+ PAGE \d+.*=+$")
_ROMAN = re.compile(r"^[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+$")


def normalize_pdf_text(raw: str, running_head: str | None = None) -> str:
    """整理 PDF 抽出的文字：拼回被拆开的编号和小数（“5.\\n9.\\n1”→“5.9.1”），去掉页眉、页码，
    把一个条款被排版折断的多行接成一段。"""
    lines = [ln.rstrip() for ln in raw.replace("\r", "").split("\n")]
    # 1) 去页分隔标记、页眉，以及页眉前面单独成行的页码（两位页码会被拆成两行）
    keep: list[str] = []
    for ln in lines:
        s = ln.strip()
        if _PAGE_MARK.match(s):
            continue
        if running_head and s.replace(" ", "") == running_head.replace(" ", ""):
            while keep and (re.fullmatch(r"\d{1,2}", keep[-1].strip()) or _ROMAN.match(keep[-1].strip())
                            or not keep[-1].strip()):
                keep.pop()
            continue
        keep.append(ln)
    text = "\n".join(keep)
    # 2) 编号和小数被拆行："4.\n1.\n1 可能" → "4.1.1 可能"；"19.\n5% VOL" → "19.5% VOL"
    text = re.sub(r"(\d)\.\n(?=\d)", r"\1.", text)
    # 3) 术语条目 "3.1\n有限空间 confinedspace" 保持两行；其余折行在下一步按条款合并
    return text


_GB_NO = re.compile(r"^(\d+(?:\.\d+)*)[ 　]+(\S.*)$")
_GB_NO_ONLY = re.compile(r"^(\d+(?:\.\d+)+)$")
_GB_ITEM_A = re.compile(r"^([a-z])\)[ 　]*(.*)$")
_GB_ITEM_1 = re.compile(r"^(\d+)\)[ 　]*(.*)$")
_GB_APPENDIX = re.compile(r"^附[ 　]*录[ 　]*([A-Z])$")


def _join(parts: list[str]) -> str:
    out = ""
    for p in parts:
        p = p.strip()
        if not p:
            continue
        # 中文之间直接拼，西文单词之间留空格
        if out and out[-1].isascii() and out[-1].isalnum() and p[0].isascii() and p[0].isalnum():
            out += " "
        out += p
    return out


def parse_gb(text: str, doc_id: str, first_chapter: str = "1") -> list[Clause]:
    """解析国标正文与附录。text 应先经 normalize_pdf_text。从“1 范围”开始，之前的封面、目次、前言跳过。"""
    lines = [ln.strip() for ln in text.split("\n")]
    # 找正文起点：编号等于 first_chapter 的章标题第二次出现（第一次在目次里）
    first = next((ln for ln in lines if (m := _GB_NO.match(ln)) and m.group(1) == first_chapter), None)
    starts = [i for i, ln in enumerate(lines) if first is not None and ln == first]
    start = starts[1] if len(starts) > 1 else (starts[0] if starts else 0)
    clauses: dict[str, Clause] = {}
    order: list[str] = []
    cur: str | None = None          # 当前条款编号
    cur_a: str | None = None        # 当前 a) 列项
    buf: list[str] = []
    in_appendix: str | None = None

    def flush() -> None:
        nonlocal buf
        if cur and buf:
            c = clauses[cur_target()]
            c.text = _join([c.text, *buf])
        buf = []

    def cur_target() -> str:
        return target[0]

    target = [""]

    def add(no: str, label: str, text_: str, kind: str, parent: str | None, title: str | None = None) -> None:
        clauses[no] = Clause(no, label, text_, kind, parent, title)
        order.append(no)
        if parent and parent in clauses:
            clauses[parent].children.append(no)
        target[0] = no

    def parent_of(no: str) -> str | None:
        return no.rsplit(".", 1)[0] if "." in no else None

    i = start
    while i < len(lines):
        ln = lines[i]
        i += 1
        if not ln:
            continue
        m_app = _GB_APPENDIX.match(ln)
        if m_app:
            flush()
            letter = m_app.group(1)
            in_appendix = letter
            nature = lines[i].strip("()（） ") if i < len(lines) else ""
            title = lines[i + 1] if i + 1 < len(lines) else ""
            i += 2
            add(f"附录{letter}", f"附录 {letter}", "", "appendix", None, title=f"{title}（{nature}）")
            cur, cur_a = f"附录{letter}", None
            continue
        if in_appendix:
            buf.append(ln)
            continue
        m = _GB_NO.match(ln)
        m_only = _GB_NO_ONLY.match(ln)
        if m_only and not m:  # 术语条目：编号单独一行，下一行是术语名
            flush()
            no = m_only.group(1)
            term = lines[i] if i < len(lines) else ""
            i += 1
            add(no, no, "", "clause", parent_of(no), title=term)
            cur, cur_a = no, None
            continue
        if m and _is_clause_no(m.group(1), order, clauses):
            flush()
            no, rest = m.group(1), m.group(2)
            depth = no.count(".")
            # 章和节标题很短且不以句号结尾；条文以句号/冒号结尾或较长
            is_heading = depth <= 1 and len(rest) <= 20 and not rest.endswith(("。", ":", "："))
            if is_heading:
                add(no, no, "", "chapter" if depth == 0 else "section", parent_of(no), title=rest)
            else:
                add(no, no, rest, "clause", parent_of(no))
            cur, cur_a = no, None
            continue
        ma = _GB_ITEM_A.match(ln)
        if ma and cur:
            flush()
            no = f"{cur}.{ma.group(1)}"
            add(no, f"{cur} {ma.group(1)})", ma.group(2), "item", cur)
            cur_a = no
            continue
        m1 = _GB_ITEM_1.match(ln)
        if m1 and cur_a:
            flush()
            no = f"{cur_a}.{m1.group(1)}"
            add(no, f"{clauses[cur_a].label} {m1.group(1)})", m1.group(2), "item", cur_a)
            continue
        buf.append(ln)
    flush()
    return [clauses[n] for n in order]


def _is_clause_no(no: str, order: list[str], clauses: dict[str, Clause]) -> bool:
    """排除正文里碰巧出现在行首的数字（如“1 的规定”）：新编号必须是已有编号的合理后继。"""
    parts = [int(x) for x in no.split(".")]
    numeric = [n for n in order if re.fullmatch(r"\d+(\.\d+)*", n)]
    if not numeric:
        return True
    if len(parts) == 1:
        tops = [int(n) for n in numeric if "." not in n]
        return parts[0] == (max(tops) + 1 if tops else 1)
    parent = ".".join(map(str, parts[:-1]))
    if parent not in clauses:
        return False
    sibs = [int(n.rsplit(".", 1)[1]) for n in numeric if n.rsplit(".", 1)[0] == parent and n.count(".") == len(parts) - 1]
    return parts[-1] == (max(sibs) + 1 if sibs else 1)


# ---------------------------------------------------------------- 法规体例

_CHAPTER = re.compile(r"^第([一二三四五六七八九十百零〇]+)章\s*(.*)$")
_ARTICLE = re.compile(r"^第([一二三四五六七八九十百零〇]+)条\s*(.*)$")
_ITEM_CN = re.compile(r"^[（(]([一二三四五六七八九十]+)[）)]\s*(.*)$")


def parse_statute(text: str, doc_id: str) -> list[Clause]:
    """解析“第×条”体例。每个自然段一行。款 = 条内的自然段；项 = （一）（二）…，挂在它前面的款下。"""
    clauses: list[Clause] = []
    by_no: dict[str, Clause] = {}
    chapter: str | None = None
    art: str | None = None
    para_idx = 0
    para: str | None = None

    def add(c: Clause) -> None:
        clauses.append(c)
        by_no[c.no] = c
        if c.parent and c.parent in by_no:
            by_no[c.parent].children.append(c.no)

    for raw in text.split("\n"):
        ln = raw.strip()
        if not ln:
            continue
        mc = _CHAPTER.match(ln)
        if mc and len(mc.group(2)) <= 20:
            n = cn2int(mc.group(1))
            if f"C{n}" in by_no:
                if any(c.kind == "article" for c in clauses):
                    break       # 已有条文后章号重现：第二份正文
                clauses.clear()  # 还没有条文：前面那些是目录，丢弃后从正文重新开始
                by_no.clear()
            chapter = f"C{n}"
            add(Clause(chapter, f"第{mc.group(1)}章", "", "chapter", None, title=mc.group(2)))
            art = para = None
            continue
        ma = _ARTICLE.match(ln)
        if ma:
            n = cn2int(ma.group(1))
            if f"A{n}" in by_no:
                break  # 条号重新出现：正文文件里附了第二份（如 PDF 附件版），只取第一份完整的
            art = f"A{n}"
            add(Clause(art, f"第{ma.group(1)}条", "", "article", chapter))
            para_idx = 1
            para = f"{art}.P1"
            add(Clause(para, f"第{ma.group(1)}条第一款", ma.group(2), "para", art))
            continue
        if art is None:
            continue  # 条文开始前的标题、发布令等
        if ln.startswith("#"):
            break     # 条文之后出现新的标题行：正文结束（后面是附件、PDF 版等）
        mi = _ITEM_CN.match(ln)
        if mi and para:
            n = cn2int(mi.group(1))
            add(Clause(f"{para}.I{n}", f"{by_no[para].label}第（{mi.group(1)}）项", mi.group(2), "item", para))
            continue
        para_idx += 1
        para = f"{art}.P{para_idx}"
        add(Clause(para, f"{by_no[art].label}第{_int2cn(para_idx)}款", ln, "para", art))
    # 条的全文 = 各款各项拼接，便于整条引用
    for c in clauses:
        if c.kind == "article":
            c.text = "\n".join(_full_text(c, by_no))
    return clauses


def _full_text(c: Clause, by_no: dict[str, Clause]) -> list[str]:
    out: list[str] = []
    for ch in c.children:
        k = by_no[ch]
        if k.kind == "item":
            out.append(f"（{k.label.rsplit('（', 1)[1].rstrip('）项')}）{k.text}")
        else:
            out.append(k.text)
        out.extend(_full_text(k, by_no))
    return out


def _int2cn(n: int) -> str:
    digits = "零一二三四五六七八九"
    if n < 10:
        return digits[n]
    if n < 20:
        return "十" + (digits[n % 10] if n % 10 else "")
    if n < 100:
        return digits[n // 10] + "十" + (digits[n % 10] if n % 10 else "")
    return str(n)


# ---------------------------------------------------------------- 通知、目录、修改决定体例（“一、……”分项）

_OL_H1 = re.compile(r"^([一二三四五六七八九十]+)、\s*(.+)$")
_OL_ITEM = re.compile(r"^(\d+)[.．]\s*(.+)$")


def parse_outline(text: str, doc_id: str, style: str = "catalogue") -> list[Clause]:
    """按“一、……”分项的文件：通知与目录（style=catalogue，锚点 一、一.1、说明、前言）、
    法律修改决定（style=decision，锚点 第一项、第二项……、施行条款）。"""
    lines = [ln.strip() for ln in text.split("\n") if ln.strip() and not ln.startswith("#")]
    out: list[Clause] = []
    cur: Clause | None = None          # 当前的一级分项
    sub: Clause | None = None          # 当前的小项
    pre: list[str] = []
    for ln in lines:
        m1 = _OL_H1.match(ln)
        if m1 and (style == "decision" or len(ln) <= 30):
            no = f"第{m1.group(1)}项" if style == "decision" else m1.group(1)
            title = m1.group(2).rstrip("：:")
            cur = Clause(no, f"{m1.group(1)}、{title}", ln, "section", title=title)
            sub = None
            out.append(cur)
            continue
        if style == "decision" and re.match(r"^本决定自.{0,20}施行", ln):
            cur = sub = None
            out.append(Clause("施行条款", "施行条款", ln, "note", title="施行"))
            continue
        if style == "catalogue" and ln.startswith("说明："):
            cur = sub = None
            out.append(Clause("说明", "说明", ln, "note", title="说明"))
            continue
        if cur is None:
            if out and out[-1].kind == "note":      # 说明、施行条款后面的续行
                out[-1].text += "\n" + ln
            elif not out:
                pre.append(ln)
            continue
        mi = _OL_ITEM.match(ln) if style == "catalogue" else None
        if mi:
            title = mi.group(2).split("：", 1)[0] if "：" in mi.group(2)[:24] else None
            sub = Clause(f"{cur.no}.{mi.group(1)}", f"{cur.label} 第{mi.group(1)}项", f"{cur.title}：{mi.group(2)}", "item",
                         parent=cur.no, title=title)
            cur.children.append(sub.no)
            out.append(sub)
        elif sub is not None:
            sub.text += ln
        cur.text += "\n" + ln
    if pre:
        out.insert(0, Clause("前言", "前言", "\n".join(pre), "preamble", title="前言"))
    return out
