#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""blind_a.jsonl 自检脚本。

只读本目录下的 blind_a.jsonl 和 sources/，结果写到 check-result.txt。
用法：python3 check.py
退出码：0 = 全部通过；1 = 有不通过项。
"""
import datetime
import json
import os
import re
import sys
from collections import Counter, defaultdict

BASE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(BASE, "sources")
QFILE = os.path.join(BASE, "blind_a.jsonl")
OUT = os.path.join(BASE, "check-result.txt")

NOW = "2026-11-17"
TYPE_PLAN = [
    ("requirement", 14), ("threshold", 8), ("temporal", 8), ("penalty", 7),
    ("scope", 4), ("multi_hop", 8), ("case", 6), ("unanswerable", 5),
]
INDUSTRIES = {"冶金", "有色", "建材", "机械", "轻工", "纺织", "烟草", "商贸", "工贸"}
DIFFS = {"easy", "medium", "hard"}
DIFF_TARGET = {"easy": 20, "medium": 28, "hard": 12}
FIELDS = ["id", "type", "question", "date", "industry", "difficulty", "answer",
          "key_points", "must_not", "anchors", "quotes"]
MAX_ANCHOR_REUSE = 2


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def parse_date(s):
    if not isinstance(s, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return None
    try:
        return datetime.date.fromisoformat(s)
    except ValueError:
        return None


# ---------- 读材料 ----------
def load_file_list():
    """00-文件清单.md -> {文件编号: (生效日, 失效日或 None, 名称)}"""
    docs = {}
    for line in read(os.path.join(SRC, "00-文件清单.md")).splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 6 or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", cells[4]):
            continue
        docs[cells[0]] = (parse_date(cells[4]), parse_date(cells[5]) if cells[5] else None, cells[1])
    return docs


ENTRY_RE = re.compile(r"^【([^】\n]+)】（([^\n]*)）\n(.*?)(?=\n【|\Z)", re.S | re.M)
VALID_RE = re.compile(r"生效 (\d{4}-\d{2}-\d{2})(?:，失效 (\d{4}-\d{2}-\d{2}))?$")


def load_regulations(docs):
    """每条依据 -> dict(text, start, end, doc)。有效期取该条标题里的“生效/失效”。"""
    anchors = {}
    for doc_id in docs:
        text = read(os.path.join(SRC, doc_id + ".md"))
        for m in ENTRY_RE.finditer(text):
            aid, head, body = m.group(1), m.group(2), m.group(3).strip("\n")
            v = VALID_RE.search(head)
            if v:
                start, end = parse_date(v.group(1)), parse_date(v.group(2)) if v.group(2) else None
            else:
                start, end = docs[doc_id][0], docs[doc_id][1]
            anchors[aid] = {"text": body, "start": start, "end": end, "doc": doc_id}
    return anchors


def load_penalty_cases():
    """案例-行政处罚.md -> {'P0001#事实': 文本, 'P0001#处罚': 文本}"""
    out = {}
    text = read(os.path.join(SRC, "案例-行政处罚.md"))
    for block in re.split(r"^## (?=P\d{4})", text, flags=re.M)[1:]:
        pid = block[:5]
        fact = re.search(r"\*\*事实\*\*：(.*?)(?=\n\*\*处罚\*\*：|\Z)", block, re.S)
        pen = re.search(r"\*\*处罚\*\*：(.*)\Z", block, re.S)
        out[pid + "#事实"] = fact.group(1).strip() if fact else ""
        out[pid + "#处罚"] = pen.group(1).strip() if pen else ""
    return out


def load_accident_cases():
    """案例-事故调查.md -> {'R0002#直接原因': [句子...], '#间接原因': [...], '#调查认定': [全部认定句子]}"""
    out = {}
    text = read(os.path.join(SRC, "案例-事故调查.md"))
    for block in re.split(r"^## (?=R\d{4})", text, flags=re.M)[1:]:
        rid = block[:5]
        groups = defaultdict(list)
        for label, sent in re.findall(r"^- （([^）]+)）(.*)$", block, re.M):
            groups[label].append(sent)
            groups["调查认定"].append(sent)
        for label in ("直接原因", "间接原因", "调查认定"):
            out[rid + "#" + label] = groups.get(label, [])
    return out


# ---------- 检查 ----------
def is_valid_on(a, day):
    return a["start"] <= day and (a["end"] is None or day < a["end"])


def main():
    docs = load_file_list()
    regs = load_regulations(docs)
    pcases = load_penalty_cases()
    rcases = load_accident_cases()

    errors = defaultdict(list)     # 题号 -> 不通过项
    warns = defaultdict(list)      # 题号 -> 提醒（不算不通过）
    notes = defaultdict(list)      # 题号 -> 说明
    global_errors = []

    rows = []
    for n, line in enumerate(read(QFILE).splitlines(), 1):
        if not line.strip():
            global_errors.append("第 %d 行是空行" % n)
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as e:
            global_errors.append("第 %d 行不是合法 JSON：%s" % (n, e))

    # 1. 行数、编号、类型数量与顺序
    if len(rows) != 60:
        global_errors.append("题数应为 60，实际 %d" % len(rows))
    ids = [r.get("id") for r in rows]
    expect_ids = ["B%03d" % i for i in range(1, 61)]
    if ids != expect_ids:
        global_errors.append("编号不是 B001–B060 连续不重复：%s" % [i for i in ids if ids.count(i) > 1 or i not in expect_ids])
    expect_types = [t for t, c in TYPE_PLAN for _ in range(c)]
    got_types = [r.get("type") for r in rows]
    type_count = Counter(got_types)
    for t, c in TYPE_PLAN:
        if type_count.get(t, 0) != c:
            global_errors.append("类型 %s 应为 %d 题，实际 %d" % (t, c, type_count.get(t, 0)))
    if got_types != expect_types:
        global_errors.append("题目没有按出题规范规定的类型顺序排列")

    anchor_use = defaultdict(set)      # 依据编号 -> 题号
    article_use = defaultdict(set)     # 条一级 -> 题号
    doc_use = defaultdict(set)         # 文件 -> 题号

    for r in rows:
        qid = r.get("id", "?")
        E, W, N = errors[qid], warns[qid], notes[qid]

        # 2. 字段
        for f in FIELDS:
            if f not in r:
                E.append("缺字段 %s" % f)
        extra = set(r) - set(FIELDS)
        if extra:
            E.append("多余字段 %s" % sorted(extra))
        if E:
            continue
        for f in ("question", "answer"):
            if not isinstance(r[f], str) or not r[f].strip():
                E.append("%s 为空" % f)
        day = parse_date(r["date"])
        if day is None:
            E.append("date 格式不对：%r" % r["date"])
            continue
        if r["industry"] is not None and r["industry"] not in INDUSTRIES:
            E.append("industry 取值不对：%r" % r["industry"])
        if r["difficulty"] not in DIFFS:
            E.append("difficulty 取值不对：%r" % r["difficulty"])
        for f, lo, hi in (("key_points", 2, 5), ("must_not", 1, 3), ("anchors", 1, 4)):
            v = r[f]
            if not isinstance(v, list) or not all(isinstance(x, str) and x.strip() for x in v):
                E.append("%s 应为非空字符串列表" % f)
            elif not lo <= len(v) <= hi:
                E.append("%s 应有 %d–%d 条，实际 %d" % (f, lo, hi, len(v)))
        if not isinstance(r["quotes"], list) or len(r["quotes"]) != len(r["anchors"]):
            E.append("quotes 与 anchors 条数不一致")
            continue
        if E:
            continue

        # 3. 题面与答案的写法
        q, a = r["question"], r["answer"]
        if re.search(r"第[一二三四五六七八九十百零〇\d]+条", q) or re.search(r"\d+\.\d+\.\d+", q):
            E.append("问题里出现了条款号")
        if r["date"] != NOW and str(day.year) not in q:
            E.append("历史场景的问题里没有写明日期（年份 %d）" % day.year)
        nsent = len([s for s in re.split(r"[。！？]", a) if s.strip("”’）) ")])
        if not 2 <= nsent <= 5:
            E.append("answer 应为 2–5 句，实际约 %d 句" % nsent)

        # 4. 依据与引句
        valid_flags = []
        for anchor, quote in zip(r["anchors"], r["quotes"]):
            anchor_use[anchor].add(qid)
            if not isinstance(quote, str) or not quote.strip():
                E.append("%s 的引句为空" % anchor)
                continue
            if re.fullmatch(r"P\d{4}#(事实|处罚)", anchor):
                doc_use["案例-行政处罚"].add(qid)
                if anchor not in pcases:
                    E.append("依据不存在：%s" % anchor)
                elif quote not in pcases[anchor]:
                    E.append("引句不是 %s 的连续片段：%s" % (anchor, quote[:30]))
                continue
            if re.fullmatch(r"R\d{4}#(直接原因|间接原因|调查认定)", anchor):
                doc_use["案例-事故调查"].add(qid)
                if anchor not in rcases:
                    E.append("依据不存在：%s" % anchor)
                elif not any(quote in s for s in rcases[anchor]):
                    E.append("引句不是 %s 某一认定句子的连续片段：%s" % (anchor, quote[:30]))
                continue
            if anchor not in regs:
                E.append("依据不存在：%s" % anchor)
                continue
            info = regs[anchor]
            doc_use[info["doc"]].add(qid)
            m = re.match(r"(.+?#(?:A\d+|\d+(?:\.\d+)?|附录[A-Z]|[^.]+))", anchor)
            article_use[m.group(1) if m else anchor].add(qid)
            if quote not in info["text"]:
                E.append("引句不是 %s 原文的连续片段：%s" % (anchor, quote[:30]))
            ok = is_valid_on(info, day)
            valid_flags.append(ok)
            if not ok:
                span = "%s 至 %s" % (info["start"], info["end"] or "今")
                if r["type"] == "temporal":
                    N.append("对比引用了 %s（有效期 %s，%s 当天不在有效期内）" % (anchor, span, r["date"]))
                else:
                    E.append("%s 在 %s 不在有效期内（%s）" % (anchor, r["date"], span))
        if r["type"] == "case":
            if not all(re.match(r"[PR]\d{4}#", x) for x in r["anchors"]):
                E.append("case 题的依据应全部是案例编号")
        elif any(re.match(r"[PR]\d{4}#", x) for x in r["anchors"]):
            W.append("非 case 题引用了案例")
        if r["type"] == "temporal":
            if valid_flags and not any(valid_flags):
                E.append("temporal 题没有任何一条依据在 %s 当天有效" % r["date"])
            if valid_flags and not all(valid_flags) and not re.search(r"有效|施行|生效|实施", a):
                E.append("temporal 题引用了已失效或未生效的文件，但 answer 没写明哪一份在当天有效")
        if r["type"] == "unanswerable":
            if not re.search(r"没有|未规定|未作规定|未收录|不涉及", a):
                E.append("unanswerable 题的 answer 没写明材料里没有规定什么")
            if not re.search(r"最接近", a):
                E.append("unanswerable 题的 answer 没写明最接近的规定")

    # 5. 同一依据编号用在超过 2 道题里
    for anchor, qs in sorted(anchor_use.items()):
        if len(qs) > MAX_ANCHOR_REUSE:
            global_errors.append("依据 %s 用在了 %d 道题里：%s" % (anchor, len(qs), "、".join(sorted(qs))))

    # ---------- 汇总 ----------
    lines = []
    failed = sorted(q for q, e in errors.items() if e)
    ok = not failed and not global_errors
    lines.append("自检时间：%s" % datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    lines.append("题目文件：%s" % QFILE)
    lines.append("总体结果：%s" % ("全部通过" if ok else "有不通过项"))
    lines.append("题数：%d；通过 %d 题；不通过 %d 题" % (len(rows), len(rows) - len(failed), len(failed)))
    lines.append("")
    lines.append("== 整体检查 ==")
    lines.extend(["不通过：" + e for e in global_errors] or ["60 行、编号连续不重复、各类型数量与顺序、依据复用次数：通过"])
    lines.append("")
    lines.append("== 各类型数量 ==")
    lines.extend("%-13s %2d（应为 %d）" % (t, type_count.get(t, 0), c) for t, c in TYPE_PLAN)
    lines.append("")
    lines.append("== 难度分布（目标大致 easy 20 / medium 28 / hard 12）==")
    diff_count = Counter(r.get("difficulty") for r in rows)
    lines.extend("%-7s %2d" % (d, diff_count.get(d, 0)) for d in ("easy", "medium", "hard"))
    if any(abs(diff_count.get(d, 0) - n) > 2 for d, n in DIFF_TARGET.items()):
        lines.append("提醒：难度分布与目标相差超过 2 题")
    lines.append("")
    lines.append("== 日期分布 ==")
    date_count = Counter(r.get("date") for r in rows)
    lines.extend("%s  %2d 题  %s" % (d, n, "（现在）" if d == NOW else "、".join(r["id"] for r in rows if r.get("date") == d))
                 for d, n in sorted(date_count.items()))
    lines.append("")
    lines.append("== 行业分布 ==")
    ind_count = Counter(r.get("industry") or "null" for r in rows)
    lines.extend("%-5s %2d" % (k, v) for k, v in ind_count.most_common())
    lines.append("")
    lines.append("== 各文件被引用的题数 ==")
    for doc in list(docs) + ["案例-行政处罚", "案例-事故调查"]:
        qs = sorted(doc_use.get(doc, ()))
        lines.append("%-24s %2d 题  %s" % (doc, len(qs), " ".join(qs)))
    lines.append("")
    lines.append("== 依据编号复用情况（上限 %d 道题）==" % MAX_ANCHOR_REUSE)
    reused = [(a, sorted(qs)) for a, qs in sorted(anchor_use.items()) if len(qs) == MAX_ANCHOR_REUSE]
    lines.append("共引用 %d 个不同的依据编号；用在 2 道题里的 %d 个；超过 2 道题的 %d 个" % (
        len(anchor_use), len(reused), sum(1 for qs in anchor_use.values() if len(qs) > MAX_ANCHOR_REUSE)))
    lines.extend("  %s：%s" % (a, "、".join(qs)) for a, qs in reused)
    multi_article = [(a, sorted(qs)) for a, qs in sorted(article_use.items()) if len(qs) > MAX_ANCHOR_REUSE]
    if multi_article:
        lines.append("说明（不算不通过）：下列条文的不同款、项分别用在了 2 道以上的题里")
        lines.extend("  %s：%s" % (a, "、".join(qs)) for a, qs in multi_article)
    lines.append("")
    lines.append("== 逐题结果 ==")
    for r in rows:
        qid = r.get("id", "?")
        status = "不通过" if errors[qid] else "通过"
        lines.append("%s  %-12s %s  %s" % (qid, r.get("type"), r.get("date"), status))
        lines.extend("      不通过：" + e for e in errors[qid])
        lines.extend("      提醒：" + w for w in warns[qid])
        lines.extend("      说明：" + n for n in notes[qid])

    with open(OUT, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines[:4]))
    for e in global_errors:
        print("整体不通过：" + e)
    for q in failed:
        for e in errors[q]:
            print("%s 不通过：%s" % (q, e))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
