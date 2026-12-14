"""从现有评分与回答生成 E5 对照报告，不调用模型或修改输入。"""
import argparse
import hashlib
import json
import math
import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / 'eval/results'
TYPES = ['threshold', 'requirement', 'temporal', 'penalty', 'scope', 'multi_hop', 'case', 'unanswerable']
GROUPS = [(f'{model}-{mode}', f'{label} / {mode}') for model, label in [('dsflash', 'DeepSeek Flash'), ('glm53', 'GLM-5.3')] for mode in ['closed', 'rag', 'tools', 'pack', 'web', 'webpack']] + [('local-closed', '本地 8B / closed'), ('local-rag', '本地 8B / rag'), ('local-pack', '本地 8B / pack'), ('nexent-qwen3-8b', '本地 8B / Nexent')]
METRICS = ['严格正确率', '要点覆盖率', '引用命中率（至少一条标准锚点）', '引用全中率', '引用可核验率', '时效正确率（非 temporal 类）', '该拒答的拒答率', '误拒率', '出现禁止内容的题数', '平均耗时（秒）']


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else None


def read_lines(path):
    if not path.exists(): return []
    return [json.loads(line) for line in path.read_text(encoding='utf-8-sig').splitlines() if line.strip()]


def pct(value):
    return '未完成' if value is None else f'{value * 100:.1f}%'


def cell(value):
    return '未完成' if value is None else str(value)


def domain_category(url):
    host = (urlsplit(url).hostname or '').lower().rstrip('.')
    # 标准全文站优先于政府域名。
    if any(host == x or host.endswith('.' + x) for x in ['openstd.samr.gov.cn', 'std.samr.gov.cn', 'std.sacinfo.org.cn', 'spc.org.cn', 'chinabuilding.com.cn']):
        return '标准站'
    if host.endswith('.gov.cn') or host == 'gov.cn' or host.endswith('.gov'):
        return '政府'
    if any(host == x or host.endswith('.' + x) for x in ['sohu.com', '163.com', 'qq.com', 'zhihu.com', 'weixin.qq.com', 'toutiao.com', 'baijiahao.baidu.com', 'csdn.net', 'sina.com.cn']):
        return '自媒体'
    return '其他'


def judge_key(q, answer):
    return hashlib.sha256(json.dumps(['glm-5.3', q['id'], q['key_points'], q.get('must_not'), answer], ensure_ascii=False).encode()).hexdigest()[:24]


def pair(a, b):
    ar = {r['id']: r for r in (a or {}).get('rows', []) if r.get('strict') is not None}
    br = {r['id']: r for r in (b or {}).get('rows', []) if r.get('strict') is not None}
    counts = {t: {'错→对': 0, '对→错': 0} for t in TYPES}
    ids = sorted(ar.keys() & br.keys())
    for ident in ids:
        x, y = ar[ident], br[ident]
        if not x['strict'] and y['strict']: counts[x['type']]['错→对'] += 1
        if x['strict'] and not y['strict']: counts[x['type']]['对→错'] += 1
    up = sum(v['错→对'] for v in counts.values()); down = sum(v['对→错'] for v in counts.values())
    n = up + down
    p = min(1.0, 2 * sum(math.comb(n, i) for i in range(min(up, down) + 1)) / 2**n) if n else 1.0
    return {'配对题数': len(ids), '错→对': up, '对→错': down, '精确双侧p': p, '分题型': counts} if ids else None


def web_stats(answers):
    searches = opens = questions = 0
    search_success = search_errors = open_success = open_errors = nonempty_questions = 0
    urls = []
    for a in answers:
        calls = a.get('tool_calls') or []
        s = [c for c in calls if c.get('tool') == 'web_search']
        searches += len(s); questions += bool(s)
        opens += sum(c.get('tool') == 'web_open' for c in calls)
        has_nonempty = False
        for c in calls:
            result = c.get('result')
            if isinstance(result, str):
                try: result = json.loads(result)
                except ValueError: result = None
            if not isinstance(result, dict): continue
            if c.get('tool') == 'web_search':
                if isinstance(result.get('results'), list):
                    search_success += 1
                    has_nonempty |= bool(result['results'])
                elif '错误' in result or 'error' in result: search_errors += 1
            elif c.get('tool') == 'web_open':
                if 'text_chars' in result or 'text' in result: open_success += 1
                elif '错误' in result or 'error' in result: open_errors += 1
        nonempty_questions += has_nonempty
        for c in s:
            result = c.get('result') or {}
            if isinstance(result, str):
                try: result = json.loads(result)
                except ValueError: continue
            if isinstance(result, dict):
                urls.extend(x['url'] for x in result.get('results', []) if isinstance(x, dict) and x.get('url'))
    return {'回答记录数': len(answers), '搜索题数': questions, '搜索调用数': searches, '打开调用数': opens, '搜索成功调用数': search_success, '搜索非空结果题数': nonempty_questions, '搜索错误调用数': search_errors, '打开成功调用数': open_success, '打开错误调用数': open_errors, '网址总数': len(urls), '网址分类': dict(Counter(domain_category(u) for u in urls)), '网址': urls}


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--out', type=Path, default=RESULTS); ap.add_argument('--results', type=Path, default=RESULTS)
    args = ap.parse_args(); args.out.mkdir(parents=True, exist_ok=True)
    gold = {q['id']: q for q in read_lines(ROOT / 'data/eval/e5_qa.jsonl')}
    cache = {r['key']: r['verdict'] for r in read_lines(args.results / 'e5-judge-cache.jsonl')}
    data = {}
    for name, label in GROUPS:
        score_path = args.results / f'e5-score-e5-answers-{name}.json'
        answer_path = args.results / f'e5-answers-{name}.jsonl'
        answers = read_lines(answer_path)
        data[name] = {'label': label, 'score_source': str(score_path), 'answer_source': str(answer_path), 'score': read_json(score_path), 'answers': answers, 'meta': read_json(args.results / f'e5-answers-{name}.meta.json')}
    audit = {'生成时间': datetime.now().astimezone().isoformat(), '题库': str(ROOT / 'data/eval/e5_qa.jsonl'), '组别': {}, '配对': {}, '联网统计': {}, '典型错误': []}
    lines = ['# 大模型联网与工具对照评测', '', f'报告生成时间：{audit["生成时间"]}。结果按各组评分文件和逐题回答汇总；缺失评分或指标标为“未完成”。', '', '严格正确指评审判定要点全部答到且未出现禁止内容（不可回答题按拒答及禁止内容判定），并不等于引用全部正确。要点覆盖率、引用和时效指标沿用评分脚本口径；时效指标排除 temporal 类。部分评审缺失时，严格正确率仅以已评分题为分母，不能当作完整题集结果。', '', '## 总表', '', '| 模型 / 方式 | 严格正确率 | 要点覆盖率 | 引用命中率 | 引用全中率 | 引用可核验率 | 时效正确率 | 应拒答的拒答率 | 误拒率 | 禁止内容题数 | 平均秒数 | 平均本工具调用 | 平均搜索 | 平均打开 | 已评分/总题数 |', '|---' * 15 + '|']
    at = lines.index('## 总表')
    lines[at:at] = ['本报告中的本地 8B 指 qwen3:8b。closed 是不给资料的闭卷；rag 是把所有版本条款与案例当作普通知识库，检索前 8 段；tools 是模型逐步调用细粒度图谱工具；pack 是使用一站式 regulation_lookup 并开启向量融合；web 只提供联网搜索和网页读取；webpack 同时提供联网能力与 pack 工具。Nexent 表示本地模型通过 Nexent 智能体运行，其余各行均为直接调用模型接口。', '']
    for name, _ in GROUPS:
        d = data[name]; score = d['score']; overall = (score or {}).get('总体', {})
        vals = [pct(overall.get(k)) if i < 8 else cell(overall.get(k)) for i, k in enumerate(METRICS)]
        ans = d['answers']; sums = Counter(c.get('tool') for a in ans for c in (a.get('tool_calls') or []))
        internal = sum(v for k, v in sums.items() if k in {'regulation_lookup', 'cite', 'kg_search', 'kg_node', 'violation_determine'})
        averages = [f'{n / len(ans):.2f}' if ans else '未完成' for n in (internal, sums['web_search'], sums['web_open'])]
        coverage = f'{overall.get("已评题数", 0)}/{overall.get("题数", len(gold))}' if score else '未完成'
        lines.append('| ' + ' | '.join([d['label']] + vals + averages + [coverage]) + ' |')
        audit['组别'][name] = {'评分来源': d['score_source'] if score else None, '回答来源': d['answer_source'] if ans else None, '原始评分': score, '总体': overall, '分题型': (score or {}).get('分题型', {}), '回答记录数': len(ans), '工具调用数': dict(sums), 'meta': d['meta']}
    lines += ['', '## 指标读法', '',
              '- 严格正确率以已有严格判分的题为分母；空回答按原脚本计错，未获得评审的非空回答不进入该分母。总表同时列出已评题数。',
              '- 要点覆盖率先计算每道已评题的命中要点比例，再对具有要点计数的题取平均；不是把所有题的要点合并后计算，空回答未产生要点判定时不进入该项。',
              '- 引用命中率和引用全中率仅以可回答、且标准锚点存在图谱中的题为分母，分别要求命中至少一条和全部标准锚点。没有标准锚点落图谱的题不参与这两项。',
              '- 引用可核验率按解析到的引用计数：已解析引用除以已解析与未解析引用之和。未识别为引用的文本不进入分母；能找到条款也不等于该条款支持回答结论。',
              '- 时效正确率仅统计非 temporal 类可回答题中的已解析引用。该拒答的拒答率以 unanswerable 题为分母，误拒率以其他题为分母；出现禁止内容的题数按逐题评审结果计数。',
              '- 平均耗时来自评分文件的逐题非零耗时平均，不是整批运行时间。平均工具次数按回答记录中的逻辑调用计数，包含失败尝试，不包含传输层重试；普通 rag 检索不计作图谱工具调用。',
              '- 组别表示允许使用的能力，不代表每题实际调用了所有工具；实际联网覆盖情况见后表。pack 的工具轮数上限为 6，联网组为 10，因此对照也包含可用步骤上限的差异。']
    lines += ['', '## 八类题的严格正确率', '', '| 方式 | ' + ' | '.join(TYPES) + ' |', '|---' * 9 + '|']
    for name, _ in GROUPS:
        d = data[name]; by = (d['score'] or {}).get('分题型', {})
        lines.append('| ' + d['label'] + ' | ' + ' | '.join(pct(by.get(t, {}).get('严格正确率')) for t in TYPES) + ' |')
    for model, label in [('dsflash', 'DeepSeek Flash'), ('glm53', 'GLM-5.3')]:
        lines += ['', f'## {label} 的 2×2 对照', '', '| 联网 | 我们的工具 | 方式 | 严格正确率 | 要点覆盖率 | 时效正确率 | 引用可核验率 |', '|---|---|---|---|---|---|---|']
        for mode, web, tool in [('closed', '否', '否'), ('web', '是', '否'), ('pack', '否', '是'), ('webpack', '是', '是')]:
            o = (data[f'{model}-{mode}']['score'] or {}).get('总体', {})
            lines.append('| ' + ' | '.join([web, tool, mode] + [pct(o.get(k)) for k in ['严格正确率', '要点覆盖率', '时效正确率（非 temporal 类）', '引用可核验率']]) + ' |')
        lines += ['', '四条边按共同已评分题配对；p 为精确双侧 McNemar 检验，未评题不参与。', '', '| 变化 | 配对题数 | 错→对 | 对→错 | 双侧 p | 分题型：错→对 / 对→错 |', '|---|---|---|---|---|---|']
        for a, b in [('closed', 'web'), ('pack', 'webpack'), ('closed', 'pack'), ('web', 'webpack')]:
            p = pair(data[f'{model}-{a}']['score'], data[f'{model}-{b}']['score']); audit['配对'][f'{model}:{a}->{b}'] = p
            if p:
                detail = '；'.join(f'{t} {v["错→对"]}/{v["对→错"]}' for t, v in p['分题型'].items())
                lines.append(f'| {a} → {b} | {p["配对题数"]} | {p["错→对"]} | {p["对→错"]} | {p["精确双侧p"]:.4g} | {detail} |')
            else: lines.append(f'| {a} → {b} | 未完成 | 未完成 | 未完成 | 未完成 | 未完成 |')
    lines += ['', '## 联网调用与来源', '', '网址按搜索结果出现次数统计，重复网址重复计数；标准服务或全文站按域名粗分，不保证提供全文，标准站优先于政府站。分母是各组搜索结果中记录的网址总数。', '', '| 组别 | 回答记录数 | 搜索题数 | 搜索调用数 | 打开调用数 | 网址总数 | 政府 | 标准站 | 自媒体 | 其他 |', '|---|---|---|---|---|---|---|---|---|---|']
    for name in ['dsflash-web', 'dsflash-webpack', 'glm53-web', 'glm53-webpack']:
        d = data[name]
        if not d['answers']:
            lines.append(f'| {d["label"]} | 未完成 | 未完成 | 未完成 | 未完成 | 未完成 | 未完成 | 未完成 | 未完成 | 未完成 |'); audit['联网统计'][name] = None; continue
        st = web_stats(d['answers']); audit['联网统计'][name] = st; total = st['网址总数']
        cats = [f'{st["网址分类"].get(c, 0)}/{total}（{pct(st["网址分类"].get(c, 0)/total) if total else "无分母"}）' for c in ['政府', '标准站', '自媒体', '其他']]
        lines.append('| ' + ' | '.join([d['label'], str(st['回答记录数']), str(st['搜索题数']), str(st['搜索调用数']), str(st['打开调用数']), str(total)] + cats) + ' |')
    lines += ['', '搜索题数按模型调用搜索工具计，包括失败尝试，不能据此认定每题都获得依据。成功与错误按已记录的工具结果统计，未记录结果不计入其中。Fetch 返回 HTTP 404 仅表示该读取后端未能获取可用内容，不能据此断言原站 URL 已失效。']
    for name in ['dsflash-web', 'dsflash-webpack', 'glm53-web', 'glm53-webpack']:
        st = audit['联网统计'][name]
        if st is None:
            lines.append(f'{data[name]["label"]}：联网调用统计未完成。')
        else:
            lines.append(f'{data[name]["label"]}：搜索成功 {st["搜索成功调用数"]} 次，获得非空搜索结果 {st["搜索非空结果题数"]} 题，搜索错误 {st["搜索错误调用数"]} 次；打开成功 {st["打开成功调用数"]} 次，打开错误 {st["打开错误调用数"]} 次。')
    lines += ['', '## 联网错误样本', '', '以下为评分判错的样本，依据题库及评审缓存解释，不代表已对外部资料进行独立核验。官方网页正文未做人工全量核验。']
    for name in ['dsflash-web', 'glm53-web', 'dsflash-webpack', 'glm53-webpack']:
        d = data[name]; answers = {a['id']: a for a in d['answers']}
        used_types = set()
        for row in (d['score'] or {}).get('rows', []):
            if row.get('strict') is not False or not row.get('answered') or len(used_types) >= 2 or row.get('type') in used_types: continue
            q = gold.get(row['id']); a = answers.get(row['id'])
            if not q or not a: continue
            sentences = re.split(r'(?<=[。！？；;])|\n+', a.get('answer', ''))
            citations = [part.strip() for part in sentences if re.search(r'《[^》]+》|(?:GB|AQ|MEM)[ -]?\d|第[一二三四五六七八九十\d]+条|https?://', part, re.I)]
            if not citations: continue
            excerpt = citations[0]
            v = cache.get(judge_key(q, a.get('answer', '')))
            if not v: continue
            missing = [point for point, hit in zip(q['key_points'], v['key_points']) if not hit]
            forbidden = [point for point, hit in zip(q.get('must_not') or [], v['must_not']) if hit]
            item = {'组别': name, '题号': q['id'], '问题': q['question'], '回答摘录': excerpt, '标准答案': q['answer'], '未命中要点': missing, '出现禁止内容': forbidden, '评审缓存键': judge_key(q, a['answer'])}
            audit['典型错误'].append(item)
            used_types.add(row['type'])
            missing_text = '；'.join(missing) if missing else '无'
            forbidden_text = '；'.join(forbidden) if forbidden else '无'
            lines += ['', f'**{d["label"]}，{q["id"]}**：{q["question"]}', '', f'引用句摘录：“{excerpt}”', '', f'题库标准答案：{q["answer"]}。评审判定未命中的要点为：{missing_text}；判定出现的禁止内容为：{forbidden_text}。']
            context_notes = {
                ('dsflash-web', 'Q005'): '模型先声明自己假定所问附录属于 GB/T 50493-2019，偏离题库默认的 GB 46768-2025 附录 C；问题没有明确文件名，参见“发现的问题”。',
                ('dsflash-web', 'Q027'): '完整回答已经要求审查承包方资质与安全生产条件，具体漏项是“留存审核记录”，不能把复合要点判为未命中解释成完全没有要求审查。',
                ('glm53-web', 'Q021'): '回答列出了审批人、监护人、作业人员等角色，但没有明确“作业负责人”的职责。差异是这一角色遗漏，并非所有岗位职责均未提及。',
                ('dsflash-webpack', 'Q099'): '回答已写明救援前的危害控制和自身防护，具体遗漏是“按需要请求邻近救援队伍”。该复合要点因此未全部命中，主结论“只报警而不制止不算履职”本身与题库一致。',
                ('glm53-webpack', 'Q034'): '回答正确覆盖了上风侧站位以及呼吸、眼部防护，但遗漏存在爆炸危险时采取防爆措施，属于关联要求遗漏。',
                ('glm53-webpack', 'Q056'): '回答中的日期适用、30 万至 100 万元罚款档次和新旧法区分均与题库一致；严格判错来自没有补充“依法承担相应赔偿等责任”。不能把这个样本解释为罚款金额或适用版本错误。',
            }
            if (name, q['id']) in context_notes:
                item['回答上下文复核'] = context_notes[(name, q['id'])]
                lines += ['', item['回答上下文复核']]
            if name == 'glm53-web' and q['id'] == 'Q003':
                item['回答上下文复核'] = '主答案明确区分 10 mg/m³ 与 7 ppm；扩展段落另称部分油气行业一级报警为 10 ppm，触发禁止内容标记，不能描述成主答案直接混淆单位。'
                lines += ['', '完整回答的主结论正确区分了 10 mg/m³ 与 7 ppm；随后扩展段落又称“部分油气行业企业按一级报警 10 ppm、二级报警 20 ppm 设定”，触发本题的禁止内容判定。这里反映的是额外行业信息与题库限定口径冲突，不能概括为主答案直接把两种单位混淆。本次未独立核实该扩展段落所引行业标准。']
            if name == 'dsflash-webpack' and q['id'] == 'Q102':
                item['原始资料复核'] = '评审的编造金额标记与既有原始资料矛盾，见 e5-judge-discrepancy-Q102.json；原评分保持不变。'
                lines += ['', '复核发现，这一条不能直接列作模型编造金额：回答中的连云港企业 12000 元、负责人 2400 元，分别对应原始资料 P0057/text.md 第 26–28 行；福清企业 2.5 万元、负责人 8000 元，对应 P0087/text.md 第 7–11 行。金额均有原文支持。该题未输出内部案例编号，仍保留原严格判分，但“编造未公布金额”的禁止内容标记存在评审误差。证据见 e5-judge-discrepancy-Q102.json。']
    if not audit['典型错误']: lines += ['', '未完成：没有可用的联网错误评分与对应评审缓存。']
    lines += ['', '## 与本地 8B 比较', '', '下表比较本地 pack 与两个大模型的 pack、closed 和 web；差值为大模型减本地，百分点采用评分文件中已舍入的数值。缺少评分时不计算。', '', '| 对照 | 严格正确率差（百分点） | 分题型差（百分点） |', '|---|---|---|']
    local = data['local-pack']['score'] or {}
    for name in ['dsflash-pack', 'dsflash-closed', 'dsflash-web', 'glm53-pack', 'glm53-closed', 'glm53-web']:
        other = data[name]['score'] or {}; x = other.get('总体', {}).get('严格正确率'); y = local.get('总体', {}).get('严格正确率')
        delta = f'{(x-y)*100:+.1f}' if x is not None and y is not None else '未完成'
        details = []
        for t in TYPES:
            x = other.get('分题型', {}).get(t, {}).get('严格正确率'); y = local.get('分题型', {}).get(t, {}).get('严格正确率')
            details.append(f'{t} {(x-y)*100:+.1f}' if x is not None and y is not None else f'{t} 未完成')
        lines.append(f'| {data[name]["label"]} − 本地 pack | {delta} | {"；".join(details)} |')
    lines += ['', '## 比较结论']
    def rate(name):
        return (data[name]['score'] or {}).get('总体', {}).get('严格正确率')
    x, y = rate('local-pack'), rate('nexent-qwen3-8b')
    lines.append(f'本地直连 pack 的严格正确率比 Nexent 高 {(x-y)*100:+.1f} 个百分点（负值表示更低）。' if x is not None and y is not None else '本地直连 pack 与 Nexent 的比较未完成。')
    for model, label in [('dsflash', 'DeepSeek Flash'), ('glm53', 'GLM-5.3')]:
        x, y = rate(model + '-pack'), rate('local-pack')
        lines.append(f'{label} pack 比本地 pack 的严格正确率高 {(x-y)*100:+.1f} 个百分点（负值表示更低）。' if x is not None and y is not None else f'{label} pack 与本地 pack 的比较未完成。')
        for before, after in [('closed', 'web'), ('pack', 'webpack'), ('closed', 'pack'), ('web', 'webpack')]:
            p = audit['配对'].get(f'{model}:{before}->{after}')
            if p:
                interpretation = '低于' if p['精确双侧p'] < 0.05 else '未低于'
                lines.append(f'{label} 从 {before} 到 {after}，配对的 {p["配对题数"]} 题中错变对 {p["错→对"]} 题、对变错 {p["对→错"]} 题，净增加 {p["错→对"]-p["对→错"]:+d} 题，精确双侧 p={p["精确双侧p"]:.4g}，{interpretation}常用的 0.05 门槛。')
            else: lines.append(f'{label} 从 {before} 到 {after} 的配对比较未完成。')
    lines += ['', '上述 p 值未做多重比较校正，仅作本题集的探索性配对描述；低于门槛也不证明跨题库或多次运行稳定，未低于门槛则不能据此确认存在提升。']
    lines += ['', '## 运行时间、缺失与失败', '', '时间来自各组回答文件的 meta；未记录的时间不能推定。工具错误仅统计落盘的联网工具结果，不代表没有保存结果的图谱工具一定成功。', '', '| 组别 | 开始 | 结束 | 缺失回答 | 回答错误 | strict 未评 | 联网工具错误（已记录） |', '|---|---|---|---|---|---|---|']
    for name, _ in GROUPS:
        d = data[name]; meta = d['meta'] or {}; answers = d['answers']; score = d['score']
        absent = len(set(gold) - {a['id'] for a in answers if a.get('answer')})
        errors = sum(bool(a.get('error')) for a in answers)
        unknown = sum(r.get('strict') is None for r in score.get('rows', [])) if score else None
        tool_errors = 0
        for a in answers:
            for c in a.get('tool_calls') or []:
                result = c.get('result')
                if isinstance(result, str):
                    try: result = json.loads(result)
                    except ValueError: continue
                if isinstance(result, dict) and ('错误' in result or 'error' in result): tool_errors += 1
        audit['组别'][name]['完整性'] = {'缺失回答': absent, '回答错误': errors, 'strict未评': unknown, '工具结果错误': tool_errors}
        lines.append(f'| {d["label"]} | {meta.get("started", "未知")} | {meta.get("finished", "未知")} | {absent} | {errors} | {cell(unknown)} | {tool_errors if answers else "未知"} |')
    lines += ['', '已有回答文件中的空白或错误记录如下；空回答按原评分脚本记为 strict=False。没有 error 字段时，原因写为未记录，不推断原因。']
    any_problem = False
    for name, _ in GROUPS:
        d = data[name]
        for answer in d['answers']:
            if not (answer.get('answer') or '').strip() or answer.get('error'):
                any_problem = True
                reason = str(answer.get('error') or '未记录')
                status = '空回答' if not (answer.get('answer') or '').strip() else '有回答但记录了错误'
                lines.append(f'- {d["label"]}，{answer.get("id", "题号未知")}：{status}；原因：{reason}；耗时：{cell(answer.get("seconds"))} 秒。')
    if not any_problem:
        lines.append('已有回答文件中没有空白或带 error 的记录。')
    if not data['local-closed']['answers']:
        lines.append('本地 closed 回答文件缺失，尚未完成；不逐题列出缺失题号。')
    lines += ['', '## 限制与接口', '', '评审模型为 GLM-5.3，评审自身模型可能存在偏向。联网结果随时间变化，题库快照与网络异文也可能影响评判。来源分类仅按域名粗分，官方网页正文未做人工全量核验。', '', '两模型统一使用 DeepSeek Search 和 Fetch。智谱普通搜索通过 GLM_API_KEY 和 ZHIPUAI_API_KEY 两个环境变量探测均返回 HTTP 429、代码 1113；两变量实际是同一凭据的别名。Coding MCP 返回 -401；DeepSeek 搜索接口已实测 HTTP 200。搜索每次请求 5 条，摘要截取 2000 字符，模型收到的网页正文最多 12000 字符；回答记录只保留网页 URL、标题、截断状态、正文长度、SHA-256 和前 400 字符摘录，不保存全文，因此不能从记录完整重现当时网页内容；搜索结果保留完整 URL。接口说明见 [DeepSeek 搜索文档](https://api-docs.deepseek.com/zh-cn/guides/search/) 和 [更新日志](https://api-docs.deepseek.com/updates/)。GLM 使用 Coding 接口。本次新增八组请求 temperature=0，未强制 thinking、reasoning_effort 或 max_tokens；联网最多 10 步，其余最多 6 步。根据 [DeepSeek 参数文档](https://api-docs.deepseek.com/api/create-chat-completion/)，上述省略配置默认启用思考、强度 high，思考模式默认 max_tokens 为 64K；思考模式下 temperature 无效，因此不能据此声称结果确定。旧本地 pack/rag 的参数以各组 meta 为准。', '', '## 复现命令', '', r'在仓库目录的 PowerShell 中运行。data\raw 是原始资料目录；离线向量缓存位于 models\embed，不重新下载模型。环境记录见 eval/results/e5-bigmodel-environment.json。作答命令会调用在线模型及联网接口，评分命令使用 GLM 评审；本地已有回答只评分，不调用 Ollama。', '', '```powershell', 'uv sync --extra dev --extra embed --extra nexent', "$env:PYTHONIOENCODING='utf-8'", "$env:CUDA_VISIBLE_DEVICES='-1'", "if (-not $env:DEEPSEEK_API_KEY) { $env:DEEPSEEK_API_KEY = [Environment]::GetEnvironmentVariable('DEEPSEEK_API_KEY', 'User') }", "if (-not $env:GLM_API_KEY) { $env:GLM_API_KEY = [Environment]::GetEnvironmentVariable('GLM_API_KEY', 'User') }", "$env:SHENRU_EMBED_CACHE='models\\embed'", "$env:SHENRU_EMBED_OFFLINE='1'", '[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()', '$env:PYTHONUTF8="1"']
    def note(paragraph):
        at = lines.index('## 复现命令')
        lines[at:at] = [paragraph, '']

    test_log = args.results / 'e5-bigmodel-tests-final.txt'
    if test_log.exists():
        summaries = [line.strip() for line in test_log.read_text(encoding='utf-8-sig', errors='replace').splitlines() if re.search(r'\b(?:passed|failed|deselected)\b', line)]
        test_summary = summaries[-1] if summaries else '未找到测试摘要'
    else:
        test_summary = '最终测试日志尚未生成'
    audit['最终测试摘要'] = test_summary
    note(f'最终测试日志 e5-bigmodel-tests-final.txt：{test_summary}。')
    note('GLM 评审 local-rag 时遭遇 HTTP 429、代码 1302；冷却 40 秒后的最小请求恢复 HTTP 200，但恢复四个 worker 后再次限流。曾尝试串行恢复，随后定位到超时：原样 Q072 评分使用 httpx、180 秒超时成功返回 HTTP 200，耗时 123.8 秒，超过原评分脚本的 120 秒超时；证据见 eval/results/e5-judge-timeout-diagnostic.json。最终共享传输层遇 429 后退避 60 秒、网络超时至少 600 秒，并恢复四个 worker 并发；并发请求仍可能受退避影响。耗时包含等待和退避，不能视为纯模型速度。local-pack 由原 e5_qa 完成；local-rag 使用 e5_judge_retry 替换传输后继续缓存，评审模型、提示词、缓存键及判分规则不变，e5_qa.py 未修改。GLM 按量接口最小请求也实测 HTTP 200（eval/results/e5-glm-paygo-preflight.json），正式作答和评分继续使用 Coding 接口，以保持与历史组一致。')
    note('2×2 对照中 closed 和 web 使用 CLOSED_SYS，pack 和 webpack 使用 PACK_SYS；后者还包含适用范围、日期和引用规范等指引。因此工具维度既改变检索能力，也改变提示词，不能视为完全隔离提示词的纯工具因果效应；结果仅适用于本题集及本次统一的 DeepSeek 搜索后端。')
    note('实际运行日期见各组起止时间；提示词及工具默认的“今天”沿用已有作答器固定值 2026-11-17，以保持与历史四组一致，没有随跨日运行改变。问题显式指定日期时仍按问题日期处理。')
    note('时效正确率以非 temporal 类可回答题中已解析的引用为分母，不计未引用或未解析的引用；即使为 100%，也不代表所有时间问题都正确，时间题应另看 temporal 类严格正确率。引用可核验率只衡量条款引用能否在固定图谱中解析，不验证网页内容整体真实性。')
    note('本地 closed 回答、meta 和评分从 main-run 只读导入，沿用原评分；导入核对证据见 eval/results/e5-local-closed-import.json。已核对两工作区评分脚本和题库文本一致；导入未修改 main-run、未调用 Ollama、未重新评分。')
    # 记录旧本地组实际元数据，避免套用新增组参数。
    for name in ['local-pack', 'local-rag', 'local-closed']:
        meta = data[name]['meta'] or {}
        note(f'{data[name]["label"]} 的 meta：reasoning_effort={meta.get("reasoning_effort", "未知")}，max_tokens={meta.get("max_tokens", "未知")}。')
    note('初次测试运行在系统临时目录清理时发生 PermissionError，随后使用专属临时目录重跑。评审输入仅包含回答的前 6000 字符，后续内容不会参与要点评审。评分只核验固定图谱中可解析的引用；真实外部有效引用可能被标为 unresolved 或未识别，不能据此认定凭空编造。case 题可能允许其他真实案例，但评审按题库标准答案判定，未核实外部案例。')
    note('## 发现的问题')
    note('原评分脚本的 120 秒网络超时不足以覆盖本次部分默认思考请求：Q072 实测在 123.8 秒成功返回。本次仅通过外层包装延长网络等待至至少 600 秒，未修改评分脚本、题库或判分规则。')
    note('最后一组 GLM webpack 评分在缓存覆盖 90/120 时再次触发限流；2026-11-18 02:18:55（UTC+8）的最小诊断请求返回 HTTP 429、代码 1302（账户速率限制），证据为 e5-glm-final-limit-diagnostic.json。已评题通过缓存保留，未改变正式评分接口或模型；最终未评数以前面的完整性表为准。')
    note('持续重试未恢复后，主动停止本任务的 GLM webpack 评分进程，留出两分钟无请求窗口；02:24:42 开始的单条健康检查恢复 HTTP 200（耗时 4.6 秒），随后仍以四个 worker 续评缓存未覆盖的题。e5-final-rate-recovery.jsonl 记录冷却与检查，执行日志中的该次非零退出码来自主动停止。错误码含义参见[智谱官方说明](https://docs.bigmodel.cn/cn/faq/api-code)。')
    note('执行记录中第一次 dsflash-rag-score 的非零退出码来自主动切换评分传输包装：八组作答全部完成后，在旧版评分进程准备阶段停止该任务进程，再由新批次复用全部回答和缓存继续。该条不表示模型作答失败；所有实际未评项以完整性表为准。')
    note('已有本地回答中存在空字符串却未记录 error、meta 仍报告 errors=0 的情况，具体题号已在前表后列出。原文件和原始评分均保留，空回答不被当作成功回答。新作答器为本次新增结果显式记录空回答原因。')
    note('题目 Q005 仅问“附录里氨气的报警值”，没有在问题中指定文件；题库标准答案默认指向 GB 46768-2025 附录 C，而 DeepSeek 纯联网回答选择了另一份标准并明确说明假设。该样本既反映检索对象偏离题库预期，也暴露出问题上下文不足，不能仅据此归因为编造数值。题目与评分均未修改。')
    note('DeepSeek webpack 的 Q102 被评审标记为“编造案例未公布的处罚金额”，但其四个金额均能在既有原始资料 P0057、P0087 中核对，详见错误样本复核及 e5-judge-discrepancy-Q102.json。这说明评审确有误差；本报告未改该题分数或禁止内容计数，也没有把评审标记当作独立核实的事实。原文来源为[武进区政府案例通报](https://www.wj.gov.cn/html/czwj/2025/CFFFAHCF_0627/529928.html)和[福州市应急管理局案例通报](https://www.fuzhou.gov.cn/zgfzzt/sajj/zwgk/aqxw/202309/t20230904_4668137.htm)，本次核对使用已归档文本。')
    reference_rows = (data['dsflash-closed']['score'] or {}).get('rows', [])
    if reference_rows:
        missing_cases = [r['id'] for r in reference_rows if r['type'] == 'case' and not r['gold_anchors_in_graph']]
        citation_denominator = sum(r['type'] != 'unanswerable' and bool(r['gold_anchors_in_graph']) for r in reference_rows)
        audit['案例引用口径检查'] = {'评分来源': data['dsflash-closed']['score_source'], '标准锚点未落图谱的案例题': missing_cases, '引用命中分母': citation_denominator}
        note(f'以 DeepSeek 闭卷评分文件为例，{len(missing_cases)} 道案例题的标准锚点未被当前图谱识别，题号为 {"、".join(missing_cases)}。引用命中率和引用全中率的实际分母因此为 {citation_denominator} 道题。这不表示案例回答全部错误；案例内容仍参加严格正确率，但不能用这两项引用指标评价这些案例的引用质量。当前口径保持不变。')
    for model, modes in [('dsflash', ['closed', 'rag', 'tools', 'pack', 'web', 'webpack']), ('glm53', ['web', 'webpack'])]:
        base, m, key = ('https://api.deepseek.com/v1', 'deepseek-flash', 'DEEPSEEK_API_KEY') if model == 'dsflash' else ('https://open.bigmodel.cn/api/coding/paas/v4', 'glm-5.3', 'GLM_API_KEY')
        for mode in modes:
            name = f'{model}-{mode}'; embed = ' --embed' if mode in ('pack', 'webpack') else ''
            lines.append(f'.\\.venv\\Scripts\\python.exe -m eval.e5_run --mode {mode} --base {base} --model {m} --key-env {key} --name {name} --raw data\\raw --concurrency 4{embed}')
    for name in [f'{m}-{mode}' for m, modes in [('dsflash', ['closed','rag','tools','pack','web','webpack']), ('glm53',['web','webpack'])] for mode in modes] + ['local-rag', 'local-pack', 'local-closed']:
        lines.append(f'if ((Test-Path eval/results/e5-answers-{name}.jsonl) -and -not (Test-Path eval/results/e5-score-e5-answers-{name}.json)) {{ .\\.venv\\Scripts\\python.exe -m eval.e5_qa --answers eval/results/e5-answers-{name}.jsonl --raw data\\raw --judge-base https://open.bigmodel.cn/api/coding/paas/v4 --judge-model glm-5.3 --judge-key-env GLM_API_KEY --judge-workers 4 }}')
    lines.append('# 限流恢复示例：仅在 local-rag 尚有 strict 未评时运行；已有评分不必重评。')
    lines.append('.\\.venv\\Scripts\\python.exe -m eval.e5_judge_retry --answers eval/results/e5-answers-local-rag.jsonl --raw data\\raw --judge-base https://open.bigmodel.cn/api/coding/paas/v4 --judge-model glm-5.3 --judge-key-env GLM_API_KEY --judge-workers 4')
    lines.append('# 其他组如遇限流或超时，可将对应评分命令的模块替换为 eval.e5_judge_retry，复用缓存恢复未评题；包装器使用共享 429 退避和至少 600 秒超时。')
    lines += ['.\\.venv\\Scripts\\python.exe -m eval.e5_bigmodel_report', '```', '', '本地 closed 如缺少回答，其评分命令会跳过；已有评分的组沿用原文件。']
    (args.out / 'e5-大模型对照.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    (args.out / 'e5-bigmodel-analysis.json').write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__': main()
