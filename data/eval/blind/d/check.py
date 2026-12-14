# -*- coding: utf-8 -*-
"""blind_d.jsonl 自检脚本。

用法：python3 -I check.py            （完整检查，要求 120 题）
      python3 -I check.py --partial  （出题过程中用：不检查总题数和各类型数量）
结果写到同目录的 check-result.txt，全部通过时退出码为 0。
"""
import collections
import datetime
import glob
import json
import os
import re
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(BASE, 'sources')
JSONL = os.path.join(BASE, 'blind_d.jsonl')
RESULT = os.path.join(BASE, 'check-result.txt')
PARTIAL = '--partial' in sys.argv

TYPE_PLAN = [('requirement', 26), ('threshold', 15), ('temporal', 14), ('penalty', 14),
             ('scope', 9), ('multi_hop', 16), ('case', 16), ('unanswerable', 10)]
FIELDS = ['id', 'type', 'question', 'date', 'industry', 'difficulty', 'answer',
          'key_points', 'must_not', 'anchors', 'quotes']
INDUSTRIES = {'冶金', '有色', '建材', '机械', '轻工', '纺织', '烟草', '商贸', '工贸'}
DIFFS = ('easy', 'medium', 'hard')
DIFF_TARGET = {'easy': 40, 'medium': 55, 'hard': 25}
NOW = '2026-11-17'
TEMPORAL_WORDS = ['当时有效', '当天有效', '当日有效', '仍然有效', '仍有效', '尚未施行', '尚未实施',
                  '尚未生效', '已失效', '已经失效', '已废止', '才施行', '才实施', '起施行', '起实施',
                  '已施行', '已实施', '已生效']


def parse_date(s):
    return datetime.date(*map(int, s.split('-')))


def load_doc_table():
    docs = {}
    for line in open(os.path.join(SRC, '00-文件清单.md'), encoding='utf-8'):
        cells = [c.strip() for c in line.strip().strip('|').split('|')]
        if len(cells) >= 6 and re.match(r'\d{4}-\d{2}-\d{2}$', cells[4]):
            docs[cells[0]] = (parse_date(cells[4]), parse_date(cells[5]) if cells[5] else None, cells[1])
    return docs


def load_law():
    law = {}
    for f in sorted(glob.glob(os.path.join(SRC, '*.md'))):
        name = os.path.basename(f)
        if name.startswith('00-') or name.startswith('案例'):
            continue
        text = open(f, encoding='utf-8').read()
        for m in re.finditer(r'【([^】]+)】（([^\n]*)）\n(.*?)(?=\n【|\Z)', text, re.S):
            law[m.group(1)] = m.group(3).strip('\n')
    return law


def load_cases():
    cases = {}
    text = open(os.path.join(SRC, '案例-行政处罚.md'), encoding='utf-8').read()
    for part in re.split(r'\n(?=## )', text)[1:]:
        cid = re.match(r'## (\S+?)　', part).group(1)
        m = re.search(r'\*\*事实\*\*：(.*?)\n\n\*\*处罚\*\*：(.*)\Z', part, re.S)
        cases[cid + '#事实'] = [m.group(1)]
        cases[cid + '#处罚'] = [m.group(2)]
    text = open(os.path.join(SRC, '案例-事故调查.md'), encoding='utf-8').read()
    for part in re.split(r'\n(?=## )', text)[1:]:
        cid = re.match(r'## (\S+?)　', part).group(1)
        every = []
        cases.setdefault(cid + '#直接原因', [])
        cases.setdefault(cid + '#间接原因', [])
        for line in part.split('\n'):
            m = re.match(r'- （(直接原因|间接原因|管理问题|监管问题)）(.*)', line)
            if m:
                every.append(m.group(2))
                if m.group(1) in ('直接原因', '间接原因'):
                    cases[cid + '#' + m.group(1)].append(m.group(2))
        cases[cid + '#调查认定'] = every
    return cases


def main():
    docs = load_doc_table()
    law = load_law()
    cases = load_cases()
    boundaries = sorted({d for v in docs.values() for d in v[:2] if d})

    errors = []      # (题号, 说明)
    warnings = []
    items = []
    if not os.path.exists(JSONL):
        errors.append(('-', '找不到 blind_d.jsonl'))
    else:
        for n, line in enumerate(open(JSONL, encoding='utf-8'), 1):
            if not line.strip():
                errors.append(('第%d行' % n, '空行'))
                continue
            try:
                items.append(json.loads(line))
            except Exception as e:  # noqa
                errors.append(('第%d行' % n, 'JSON 解析失败：%s' % e))

    def err(i, msg):
        errors.append((i, msg))

    # ---------- 一、总体：题数、编号、类型顺序 ----------
    ids = [it.get('id') for it in items]
    dup = [k for k, v in collections.Counter(ids).items() if v > 1]
    if dup:
        err('-', '编号重复：%s' % dup)
    if not PARTIAL:
        if len(items) != 120:
            err('-', '题数应为 120，实际 %d' % len(items))
        expect_ids = ['N%03d' % i for i in range(1, 121)]
        if ids != expect_ids:
            err('-', '编号不是 N001–N120 连续排列')
        expect_types = [t for t, n in TYPE_PLAN for _ in range(n)]
        got_types = [it.get('type') for it in items]
        cnt = collections.Counter(got_types)
        for t, n in TYPE_PLAN:
            if cnt.get(t, 0) != n:
                err('-', '类型 %s 应有 %d 题，实际 %d' % (t, n, cnt.get(t, 0)))
        if len(items) == 120 and got_types != expect_types:
            err('-', '各类型没有按出题要求顺序排列')

    anchor_use = collections.defaultdict(list)
    article_use = collections.defaultdict(list)
    case_use = collections.defaultdict(list)
    doc_use = collections.defaultdict(set)

    # ---------- 二、逐题 ----------
    for it in items:
        i = it.get('id', '?')
        for f in FIELDS:
            if f not in it:
                err(i, '缺字段 %s' % f)
        if any(f not in it for f in FIELDS):
            continue
        if not re.match(r'N\d{3}$', str(i)):
            err(i, '编号格式不对')
        if it['type'] not in dict(TYPE_PLAN):
            err(i, '类型不在八种之内：%s' % it['type'])
        if it['difficulty'] not in DIFFS:
            err(i, '难度取值不对：%s' % it['difficulty'])
        if it['industry'] is not None and it['industry'] not in INDUSTRIES:
            err(i, '行业取值不对：%s' % it['industry'])
        for f in ('question', 'answer'):
            if not isinstance(it[f], str) or len(it[f].strip()) < 8:
                err(i, '%s 为空或过短' % f)
        # 日期
        date = None
        if not re.match(r'\d{4}-\d{2}-\d{2}$', str(it['date'])):
            err(i, 'date 格式不对：%s' % it['date'])
        else:
            try:
                date = parse_date(it['date'])
            except ValueError:
                err(i, 'date 不是真实日期：%s' % it['date'])
        # 问题里不出现条款号
        if re.search(r'第[一二三四五六七八九十百零〇\d]+条|\d+\.\d+(\.\d+)*\s*条', it['question']):
            err(i, '问题里出现了条款号')
        # 答案句数 2–5
        sents = [s for s in re.split(r'[。！？]', it['answer']) if s.strip()]
        if not 2 <= len(sents) <= 5:
            err(i, 'answer 应为 2–5 句，实际 %d 句' % len(sents))
        # 列表字段
        for f, lo, hi in (('key_points', 2, 5), ('must_not', 1, 3), ('anchors', 1, 4)):
            v = it[f]
            if not isinstance(v, list) or not lo <= len(v) <= hi or not all(isinstance(x, str) and x.strip() for x in v):
                err(i, '%s 应为 %d–%d 条非空字符串' % (f, lo, hi))
        if not isinstance(it['quotes'], list) or len(it['quotes']) != len(it['anchors']):
            err(i, 'quotes 与 anchors 条数不一致')
            continue
        if len(set(it['anchors'])) != len(it['anchors']):
            err(i, 'anchors 内有重复')

        # 依据与引句
        valid_flags = []
        this_cases = set()
        for a, q in zip(it['anchors'], it['quotes']):
            anchor_use[a].append(i)
            if not isinstance(q, str) or len(q.strip()) < 6:
                err(i, '引句过短或为空：%s' % a)
                continue
            if a in law:
                doc = a.split('#')[0]
                doc_use[doc].add(i)
                m = re.match(r'(.+#A\d+)(\.[PI]\d+)*$', a)
                article_use[m.group(1) if m else a].append(i)
                if q not in law[a]:
                    err(i, '引句不是 %s 原文的连续片段' % a)
                if doc not in docs:
                    err(i, '文件清单里没有 %s' % doc)
                elif date:
                    start, end, _ = docs[doc]
                    valid_flags.append((a, start <= date and (end is None or date < end)))
            elif a in cases:
                cid = a.split('#')[0]
                this_cases.add(cid)
                doc_use['案例-行政处罚' if cid.startswith('P') else '案例-事故调查'].add(i)
                if not any(q in seg for seg in cases[a]):
                    err(i, '引句不是 %s 对应原文的连续片段' % a)
            else:
                err(i, '依据编号在材料里找不到：%s' % a)

        # 有效期
        invalid = [a for a, ok in valid_flags if not ok]
        if it['type'] == 'temporal':
            if valid_flags and not any(ok for a, ok in valid_flags):
                err(i, 'temporal 题没有任何一条依据在 %s 有效' % it['date'])
            if invalid and not any(w in it['answer'] for w in TEMPORAL_WORDS):
                err(i, '引用了当天无效的 %s，但 answer 没写明哪一份在当天有效' % invalid)
            if date and min(abs((date - b).days) for b in boundaries) > 45:
                err(i, 'temporal 题日期 %s 不在任何新旧交替日前后 45 天内' % it['date'])
        elif invalid:
            err(i, '依据在 %s 不在有效期内：%s' % (it['date'], invalid))
        if it['type'] != 'temporal' and date and it['date'] != NOW:
            # 非 temporal 的历史场景题：问题里要写明年份
            if str(date.year) not in it['question']:
                err(i, '历史场景题的问题里没有写明日期（%s）' % it['date'])
        if it['type'] == 'temporal' and date and str(date.year) not in it['question']:
            err(i, 'temporal 题的问题里没有写明日期')

        # 案例题
        if it['type'] == 'case':
            if len(this_cases) != 1 or any(a in law for a in it['anchors']):
                err(i, 'case 题应只引用同一起案例')
            for c in this_cases:
                case_use[c].append(i)
        elif this_cases:
            err(i, '非 case 题引用了案例依据')
        # 无答案题
        if it['type'] == 'unanswerable':
            if not re.search(r'没有|未作|未规定|未给出|未收录|不涉及', it['answer']):
                err(i, 'unanswerable 题的答案没有写明材料未作规定')

    # ---------- 三、跨题 ----------
    for a, qs in sorted(anchor_use.items()):
        if len(qs) > 3:
            err('-', '依据 %s 用在了 %d 道题里（上限 3）：%s' % (a, len(qs), qs))
    for c, qs in sorted(case_use.items()):
        if len(qs) > 1:
            err('-', '案例 %s 出了 %d 道题（上限 1）：%s' % (c, len(qs), qs))
    for a, qs in sorted(article_use.items()):
        if len(set(qs)) > 3:
            warnings.append('同一条（含其款、项）%s 涉及 %d 道题：%s' % (a, len(set(qs)), sorted(set(qs))))
    dcnt = collections.Counter(it.get('difficulty') for it in items)
    if not PARTIAL:
        for d in DIFFS:
            if abs(dcnt.get(d, 0) - DIFF_TARGET[d]) > 3:
                err('-', '难度 %s 应约 %d 题，实际 %d' % (d, DIFF_TARGET[d], dcnt.get(d, 0)))
        missing_docs = [d for d in docs if not doc_use.get(d)]
        if missing_docs:
            warnings.append('没有被任何题引用的文件：%s' % missing_docs)

    # ---------- 输出 ----------
    out = []
    out.append('blind_d.jsonl 自检结果%s' % ('（过程检查，未核对总题数）' if PARTIAL else ''))
    out.append('检查时间：%s' % datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    out.append('题数：%d' % len(items))
    out.append('类型：' + '，'.join('%s %d' % (t, sum(1 for it in items if it.get('type') == t)) for t, _ in TYPE_PLAN))
    out.append('难度：' + '，'.join('%s %d' % (d, dcnt.get(d, 0)) for d in DIFFS))
    out.append('各文件被引用的题数：' + '，'.join('%s %d' % (d, len(doc_use[d])) for d in sorted(doc_use)))
    out.append('被引用的不同依据编号：%d 个；单个依据最多用在 %d 道题' % (
        len(anchor_use), max([len(v) for v in anchor_use.values()] or [0])))
    out.append('')
    out.append('检查项：题数与编号、类型数量与顺序、字段齐全、日期格式、问题不含条款号、答案句数、'
               '依据编号存在、引句为原文连续片段、依据在 date 当天有效、temporal 日期贴近交替日、'
               '同一依据不超过 3 题、每起案例不超过 1 题、难度分布')
    out.append('')
    if errors:
        out.append('未通过：%d 处' % len(errors))
        for i, msg in errors:
            out.append('  [%s] %s' % (i, msg))
    else:
        out.append('全部通过。')
    if warnings:
        out.append('')
        out.append('提示（不算未通过）：')
        for w in warnings:
            out.append('  ' + w)
    text = '\n'.join(out) + '\n'
    open(RESULT, 'w', encoding='utf-8').write(text)
    print(text)
    return 1 if errors else 0


if __name__ == '__main__':
    sys.exit(main())
