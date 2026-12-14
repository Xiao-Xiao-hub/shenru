#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""blind_c.jsonl 自检脚本。

用法：python3 check.py
读取同目录下的 blind_c.jsonl 和 sources/，逐题检查，结果写到 check-result.txt。
全部通过时退出码为 0，否则为 1。
"""
import datetime
import json
import os
import re
import sys
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, 'sources')
QFILE = os.path.join(HERE, 'blind_c.jsonl')
OUT = os.path.join(HERE, 'check-result.txt')

NOW = '2026-11-17'
TYPE_PLAN = [('requirement', 16), ('threshold', 9), ('temporal', 9), ('penalty', 9),
             ('scope', 5), ('multi_hop', 10), ('case', 8), ('unanswerable', 6)]
DIFF_PLAN = {'easy': 24, 'medium': 33, 'hard': 15}
INDUSTRIES = {'冶金', '有色', '建材', '机械', '轻工', '纺织', '烟草', '商贸', '工贸'}
FIELDS = ['id', 'type', 'question', 'date', 'industry', 'difficulty', 'answer',
          'key_points', 'must_not', 'anchors', 'quotes']
CASE_PARTS_P = {'事实', '处罚'}
CASE_PARTS_R = {'直接原因', '间接原因', '调查认定'}


# ---------------------------------------------------------------- 读材料
def load_file_list():
    """00-文件清单.md -> {编号: (生效日, 失效日或 None)}"""
    docs = {}
    for line in open(os.path.join(SRC, '00-文件清单.md'), encoding='utf-8'):
        cells = [c.strip() for c in line.strip().strip('|').split('|')]
        if len(cells) >= 6 and re.match(r'^\d{4}-\d{2}-\d{2}$', cells[4]):
            docs[cells[0]] = (cells[4], cells[5] or None)
    return docs


def load_regulations(docs):
    """每份法规 .md -> {依据编号: {'text': 原文, 'start': 生效日, 'end': 失效日或 None}}"""
    ents = {}
    for name in sorted(os.listdir(SRC)):
        if not name.endswith('.md') or name.startswith('00-') or name.startswith('案例'):
            continue
        doc = name[:-3]
        cur = None
        for line in open(os.path.join(SRC, name), encoding='utf-8').read().split('\n'):
            m = re.match(r'^【([^】]+)】(.*)$', line)
            if m:
                cur = m.group(1)
                head = m.group(2)
                s = re.search(r'生效 (\d{4}-\d{2}-\d{2})', head)
                e = re.search(r'失效 (\d{4}-\d{2}-\d{2})', head)
                start = s.group(1) if s else docs.get(doc, (None, None))[0]
                end = e.group(1) if e else None
                ents[cur] = {'lines': [], 'start': start, 'end': end, 'doc': doc}
            elif cur is not None:
                ents[cur]['lines'].append(line)
    for v in ents.values():
        v['text'] = '\n'.join(v.pop('lines')).strip('\n')
    return ents


def load_cases():
    """案例 -> {'P0001#事实': [段落], 'R0002#直接原因': [认定句子...], ...}"""
    cases = {}
    txt = open(os.path.join(SRC, '案例-行政处罚.md'), encoding='utf-8').read()
    for blk in re.split(r'(?m)^## ', txt)[1:]:
        cid = re.match(r'(P\d+)', blk).group(1)
        fact = re.search(r'\*\*事实\*\*：(.*?)\n\n\*\*处罚\*\*：', blk, re.S)
        pen = re.search(r'\*\*处罚\*\*：(.*)', blk, re.S)
        cases[cid + '#事实'] = [fact.group(1)] if fact else []
        cases[cid + '#处罚'] = [pen.group(1).strip('\n')] if pen else []
    txt = open(os.path.join(SRC, '案例-事故调查.md'), encoding='utf-8').read()
    for blk in re.split(r'(?m)^## ', txt)[1:]:
        cid = re.match(r'(R\d+)', blk).group(1)
        direct, indirect, allb = [], [], []
        for m in re.finditer(r'(?m)^- （(直接原因|间接原因|管理问题|监管问题)）(.*)$', blk):
            allb.append(m.group(2))
            if m.group(1) == '直接原因':
                direct.append(m.group(2))
            elif m.group(1) == '间接原因':
                indirect.append(m.group(2))
        cases[cid + '#直接原因'] = direct
        cases[cid + '#间接原因'] = indirect
        cases[cid + '#调查认定'] = allb      # 调查认定：该报告列出的全部认定句子
    return cases


# ---------------------------------------------------------------- 小工具
def valid_date(s):
    if not isinstance(s, str) or not re.match(r'^\d{4}-\d{2}-\d{2}$', s):
        return False
    try:
        datetime.date.fromisoformat(s)
        return True
    except ValueError:
        return False


def sentence_count(s):
    """按句号、问号、感叹号数句子；引号内的句号不单独计句。"""
    s = re.sub(r'“[^”]*”', '“”', s)
    return len([p for p in re.split(r'[。！？!?]', s) if p.strip()])


def article_of(anchor):
    doc, _, loc = anchor.partition('#')
    m = re.match(r'(A\d+)', loc)
    return doc + '#' + (m.group(1) if m else loc)


def is_case_anchor(a):
    return re.match(r'^[PR]\d{4}#', a) is not None


# ---------------------------------------------------------------- 主检查
def main():
    docs = load_file_list()
    ents = load_regulations(docs)
    cases = load_cases()

    out = []
    fails = 0

    def emit(s=''):
        out.append(s)

    # ---- 读题
    rows = []
    file_errs = []
    if not os.path.exists(QFILE):
        file_errs.append('找不到 blind_c.jsonl')
        lines = []
    else:
        lines = [l for l in open(QFILE, encoding='utf-8').read().split('\n') if l.strip()]
    for i, l in enumerate(lines, 1):
        try:
            rows.append(json.loads(l))
        except Exception as ex:  # noqa
            file_errs.append('第 %d 行不是合法 JSON：%s' % (i, ex))
            rows.append({})

    # ---- 整体检查
    if len(rows) != 72:
        file_errs.append('行数应为 72，实际 %d' % len(rows))
    ids = [r.get('id') for r in rows]
    expect_ids = ['C%03d' % i for i in range(1, 73)]
    if ids != expect_ids[:len(ids)] or len(set(ids)) != len(ids):
        file_errs.append('编号应为 C001–C072 连续不重复且按顺序排列')
    expect_types = [t for t, n in TYPE_PLAN for _ in range(n)]
    got_types = [r.get('type') for r in rows]
    tc = Counter(got_types)
    for t, n in TYPE_PLAN:
        if tc.get(t, 0) != n:
            file_errs.append('类型 %s 应有 %d 题，实际 %d' % (t, n, tc.get(t, 0)))
    if got_types != expect_types[:len(got_types)]:
        file_errs.append('题目没有按出题要求规定的类型顺序排列')
    dc = Counter(r.get('difficulty') for r in rows)
    for d, n in DIFF_PLAN.items():
        if dc.get(d, 0) != n:
            file_errs.append('难度 %s 应为 %d 题，实际 %d' % (d, n, dc.get(d, 0)))

    # ---- 依据使用次数
    use = defaultdict(set)        # 依据编号 -> 题号集合
    use_article = defaultdict(set)
    case_use = defaultdict(set)   # 案例编号 -> 题号集合
    for r in rows:
        for a in set(r.get('anchors') or []):
            if not isinstance(a, str):
                continue
            use[a].add(r.get('id'))
            if is_case_anchor(a):
                case_use[a.split('#')[0]].add(r.get('id'))
            else:
                use_article[article_of(a)].add(r.get('id'))
    over = {a: sorted(q) for a, q in use.items() if len(q) > 2 and not is_case_anchor(a)}
    case_over = {c: sorted(q) for c, q in case_use.items() if len(q) > 1}

    # ---- 逐题检查
    per_q = []
    for r in rows:
        errs, warns = [], []
        qid = r.get('id', '?')
        for f in FIELDS:
            if f not in r:
                errs.append('缺字段 %s' % f)
        if errs:
            per_q.append((qid, errs, warns))
            continue
        t, q, date, ans = r['type'], r['question'], r['date'], r['answer']
        anchors, quotes = r['anchors'], r['quotes']

        # 字段类型与取值
        for f in ['id', 'type', 'question', 'date', 'difficulty', 'answer']:
            if not isinstance(r[f], str) or not r[f].strip():
                errs.append('字段 %s 应为非空字符串' % f)
        if r['industry'] is not None and r['industry'] not in INDUSTRIES:
            errs.append('industry 取值不在允许范围：%r' % r['industry'])
        if r['difficulty'] not in DIFF_PLAN:
            errs.append('difficulty 取值不对：%r' % r['difficulty'])
        for f, lo, hi in [('key_points', 2, 5), ('must_not', 1, 3), ('anchors', 1, 4)]:
            v = r[f]
            if not isinstance(v, list) or not (lo <= len(v) <= hi) or \
                    not all(isinstance(x, str) and x.strip() for x in v):
                errs.append('%s 应为 %d–%d 条非空字符串' % (f, lo, hi))
        if not isinstance(quotes, list) or not isinstance(anchors, list) or len(quotes) != len(anchors):
            errs.append('quotes 应与 anchors 一一对应（条数相同）')
            per_q.append((qid, errs, warns))
            continue
        n_sent = sentence_count(ans)
        if not (2 <= n_sent <= 5):
            errs.append('answer 应为 2–5 句，实际 %d 句' % n_sent)

        # 日期
        if not valid_date(date):
            errs.append('date 格式不对：%r' % date)
            per_q.append((qid, errs, warns))
            continue
        if date > NOW:
            errs.append('date 晚于 %s' % NOW)
        if date != NOW:
            y, mth, d = date.split('-')
            if ('%s年%d月' % (y, int(mth))) not in q:
                errs.append('历史场景的问题里没有写明日期（%s年%d月）' % (y, int(mth)))
            if t != 'case' and ('%d月%d日' % (int(mth), int(d))) not in q:
                errs.append('历史场景的问题里没有写明具体日期（%d月%d日）' % (int(mth), int(d)))

        # 问题里不出现条款号
        if re.search(r'第[一二三四五六七八九十百零〇\d]+条', q) or re.search(r'\d+\.\d+(\.\d+)*\s*条', q):
            errs.append('问题里出现了条款号')

        # 依据与引句
        valid_cnt = expired_cnt = 0
        case_ids = set()
        for a, qt in zip(anchors, quotes):
            if not isinstance(qt, str) or len(qt.strip()) < 6:
                errs.append('引句过短或为空（%s）' % a)
                continue
            if is_case_anchor(a):
                cid, part = a.split('#', 1)
                case_ids.add(cid)
                ok_part = part in (CASE_PARTS_P if cid.startswith('P') else CASE_PARTS_R)
                if not ok_part or a not in cases:
                    errs.append('案例依据在材料里找不到：%s' % a)
                    continue
                if not any(qt in seg for seg in cases[a]):
                    errs.append('引句不是该案例对应段落（句子）的连续片段：%s' % a)
                continue
            if a not in ents:
                errs.append('依据编号在材料里找不到：%s' % a)
                continue
            e = ents[a]
            if qt not in e['text']:
                errs.append('引句不是该条原文的连续片段：%s' % a)
            if e['start'] is None or e['start'] > date:
                errs.append('依据在 %s 尚未生效（生效日 %s）：%s' % (date, e['start'], a))
            elif e['end'] is not None and date >= e['end']:
                expired_cnt += 1
                if t != 'temporal':
                    errs.append('依据在 %s 已失效（失效日 %s）：%s' % (date, e['end'], a))
            else:
                valid_cnt += 1
        if t == 'temporal' and expired_cnt:
            if valid_cnt == 0:
                errs.append('temporal 题引用了已失效的旧版，但没有引用当天有效的依据')
            if not re.search(r'失效|废止', ans):
                errs.append('temporal 题引用了已失效的旧版，answer 里没有写明其已失效/废止')
            if not re.search(r'有效|适用|施行', ans):
                errs.append('temporal 题的 answer 没有写明哪一份在当天有效')
        if t == 'case':
            if not anchors or not all(is_case_anchor(a) for a in anchors):
                errs.append('case 题的依据应全部是案例编号')
            if len(case_ids) != 1:
                errs.append('case 题应只依据一个案例，实际 %d 个' % len(case_ids))
        else:
            if any(is_case_anchor(a) for a in anchors):
                errs.append('非 case 题不应引用案例（每个案例最多出 1 题）')
            if valid_cnt == 0 and not any(e.startswith('依据') or e.startswith('引句') for e in errs):
                errs.append('没有任何在 date 当天有效的依据')
        if t == 'unanswerable':
            if '没有' not in ans and '未' not in ans:
                errs.append('unanswerable 题的 answer 没有写明材料里没有规定什么')
            if '最接近' not in ans:
                errs.append('unanswerable 题的 answer 没有写明最接近的规定')
            if not any(('未' in k or '没有' in k) for k in r['key_points']):
                errs.append('unanswerable 题的 key_points 没有“指出材料未作规定”这类要点')
            if not any('编造' in k for k in r['must_not']):
                errs.append('unanswerable 题的 must_not 没有“编造……”这类说法')

        # 使用次数
        for a in set(anchors):
            if a in over:
                errs.append('依据 %s 被用在超过 2 道题里：%s' % (a, '、'.join(over[a])))
        for cid in case_ids:
            if cid in case_over:
                errs.append('案例 %s 被用在超过 1 道题里：%s' % (cid, '、'.join(case_over[cid])))
        per_q.append((qid, errs, warns))

    # ---- 输出
    emit('blind_c.jsonl 自检结果')
    emit('检查时间：%s' % datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'))
    emit('材料：%d 份法规标准、%d 个依据条目；案例 %d 起处罚、%d 起事故' % (
        len(docs), len(ents),
        len({k.split('#')[0] for k in cases if k.startswith('P')}),
        len({k.split('#')[0] for k in cases if k.startswith('R')})))
    emit()
    emit('一、整体检查')
    if file_errs:
        fails += len(file_errs)
        for e in file_errs:
            emit('  [不通过] ' + e)
    else:
        emit('  [通过] 72 行、编号 C001–C072 连续不重复、类型数量与顺序符合出题要求、难度分布 24/33/15')
    emit('  类型数量：' + '，'.join('%s %d' % (t, tc.get(t, 0)) for t, _ in TYPE_PLAN))
    emit('  难度分布：' + '，'.join('%s %d' % (d, dc.get(d, 0)) for d in ['easy', 'medium', 'hard']))
    emit()
    emit('二、依据使用次数')
    if over:
        fails += len(over)
        for a, qs in sorted(over.items()):
            emit('  [不通过] %s 用在 %d 道题：%s' % (a, len(qs), '、'.join(qs)))
    else:
        emit('  [通过] 没有任何依据编号出现在超过 2 道题里')
    if case_over:
        fails += len(case_over)
        for c, qs in sorted(case_over.items()):
            emit('  [不通过] 案例 %s 用在 %d 道题：%s' % (c, len(qs), '、'.join(qs)))
    else:
        emit('  [通过] 每个案例最多出 1 道题（共用到 %d 个案例）' % len(case_use))
    twice = sorted(a for a, q in use.items() if len(q) == 2)
    emit('  用在 2 道题里的依据（%d 个，未超限）：%s' % (len(twice), '、'.join(twice) if twice else '无'))
    art_over = {a: sorted(q) for a, q in use_article.items() if len(q) > 2}
    if art_over:
        emit('  提示（不算不通过）：按“整条”归并后（同一条的不同款、项算在一起）超过 2 道题的：')
        for a, qs in sorted(art_over.items()):
            emit('    %s：%s' % (a, '、'.join(qs)))
    emit()
    emit('三、逐题检查（字段、日期、依据是否存在、引句逐字比对、依据在 date 当天是否有效）')
    bad = 0
    for qid, errs, warns in per_q:
        if errs:
            bad += 1
            fails += len(errs)
            emit('  %s [不通过]' % qid)
            for e in errs:
                emit('      - ' + e)
        else:
            emit('  %s [通过]' % qid)
        for w in warns:
            emit('      * 提示：' + w)
    emit()
    emit('四、统计')
    doc_q = defaultdict(set)
    for r in rows:
        for a in r.get('anchors') or []:
            if isinstance(a, str):
                key = ('案例-行政处罚' if a.startswith('P') else '案例-事故调查') if is_case_anchor(a) \
                    else a.split('#')[0]
                doc_q[key].add(r.get('id'))
    emit('  各文件被引用的题数：')
    for k in sorted(doc_q):
        emit('    %-28s %d' % (k, len(doc_q[k])))
    never = sorted(set(docs) - set(doc_q))
    emit('  没有被任何题引用的文件：%s' % ('、'.join(never) if never else '无'))
    dates = Counter(r.get('date') for r in rows)
    emit('  日期分布：' + '，'.join('%s×%d' % (d, n) for d, n in sorted(dates.items())))
    emit()
    total_q = len(per_q)
    if fails == 0:
        emit('结论：全部通过（%d 题逐题检查通过，整体检查通过）' % total_q)
    else:
        emit('结论：不通过（%d 题有问题，共 %d 处）' % (bad, fails))
    open(OUT, 'w', encoding='utf-8').write('\n'.join(out) + '\n')
    print(out[-1])
    return 0 if fails == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
