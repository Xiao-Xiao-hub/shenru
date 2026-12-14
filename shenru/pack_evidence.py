"""法规问答专用的口语归一及案例原文检索，不改变其他工具的索引。"""
from __future__ import annotations

import re

from .reason.violation import BM25, grams
from .onto.schema import element_keywords


QUERY_ALIASES = {
        "台帐": "台账", "清於": "清淤", "测气": "气体检测", "气检": "气体检测",
        "测爆仪": "可燃性气体检测报警仪", "四合一": "气体检测报警仪",
        "护眼": "眼面防护用品", "护目": "眼面防护用品", "呼吸防护": "呼吸防护用品",
        "联络": "信息沟通", "对讲机": "信息沟通", "作业票": "作业审批表",
        "收尾": "完工验收", "撤场": "完工验收", "风机": "机械通风",
        "停工": "中断作业", "回去": "恢复作业", "下井": "进入有限空间",
        "外包": "发包", "劳保": "个体防护装备", "醋酸": "乙酸",
        "透气": "自然通风", "开盖": "开启出入口", "开井盖": "开启出入口自然通风",
        "进入签字": "进入确认", "口头同意": "进入确认签字同意", "逃生用品": "逃生呼吸器",
        "求援": "应急救援", "下去救": "应急救援", "紧急处置": "应急处置",
        "身上穿戴": "个体防护装备", "帮工": "参与作业",
    }


def expand_query(question: str) -> str:
    """只补通用词语别名，不加入条号、答案或具体题目的映射。"""
    additions = [value for key, value in QUERY_ALIASES.items() if key in question and value not in question]
    return question + (" " + " ".join(dict.fromkeys(additions)) if additions else "")


def industry_text(text: str) -> str:
    """物质名称中的可燃气不表示燃气行业。"""
    return re.sub(r"可燃(?:性)?气(?:体)?", "气体", text)


def case_intent(question: str) -> str | None:
    """事故原因、伤亡或调查报告优先事故；明确举例处罚时才用执法案例。"""
    if re.search(r"调查报告|调查认定|法医|专家意见|事故.{0,8}(案例|例子)|案例.{0,8}事故", question):
        return "Incident"
    if re.search(r"事故|出事|伤亡|死亡|遇难|缺氧", question) and re.search(r"找|有没有|举|一例|有过|发生过|出过|报告", question):
        return "Incident"
    if re.search(r"案例|实例|例子|先例|案子|处罚过|被罚|罚过", question):
        return "PenaltyCase"
    return None


def sentences(text: str) -> list[str]:
    return [x.strip() for x in re.findall(r"[^。！？\n]+[。！？]?", text or "") if x.strip()]


def excerpt(text: str, question: str, budget: int = 900) -> str:
    """按整句选摘；兼顾首句事实与末句处置，不从金额、条件或句子中间截断。"""
    if len(text or "") <= budget:
        return text or ""
    parts = sentences(text)
    scores = BM25({str(i): grams(s) for i, s in enumerate(parts)}).scores(grams(question))
    order = sorted(range(len(parts)), key=lambda i: -(scores.get(str(i), 0) + (1 if i in (0, len(parts)-1) else 0)))
    chosen = []
    size = 0
    for i in order:
        if size + len(parts[i]) <= budget or not chosen:
            chosen.append(i)
            size += len(parts[i])
    return " […] ".join(parts[i] for i in sorted(chosen))


class CaseEvidence:
    """用现有 BM25 检索完整处罚事实、处罚结果及事故报告段落。"""

    def __init__(self, store):
        self.store = store
        self.nodes = {n.node_id: n for t in ("Incident", "PenaltyCase") for n in store.nodes(t) if n.status != "rejected"}
        self.passages = {}
        texts = {}
        for nid, n in self.nodes.items():
            if n.type == "PenaltyCase":
                texts[nid] = " ".join(str(x or "") for x in (n.label, n.props.get("facts"), n.props.get("penalty")))
            else:
                rows = store.anchors_of("RPT-" + nid.removeprefix("INC."))
                self.passages[nid] = rows
                texts[nid] = n.label + " " + " ".join(r["text"] for r in rows)
        self.index = BM25({k: grams(v) for k, v in texts.items()})
        self.case_index = BM25({n.node_id: grams((n.props.get("facts") or "") + " " + (n.props.get("penalty") or ""))
                               for n in self.nodes.values() if n.type == "PenaltyCase"})
        self.penalty_index = BM25({n.node_id: grams(n.props.get("penalty", ""))
                                   for n in self.nodes.values() if n.type == "PenaltyCase"})

    def rank(self, question: str, kind: str, limit: int = 3):
        terms = set(grams(question))
        if kind == "PenaltyCase":
            # 案件事实是多条件查找：按稀有词的覆盖计分，避免篇幅长或重复抄法条挤掉具体事实。
            scores = {k: sum(self.case_index.idf.get(t, 0) for t in terms if t in tf)
                      for k, tf in self.case_index.tf.items()}
            focus = re.search(r"(?:按|依据)([^，。；]{2,24}?)(?:处罚|罚款)", question)
            p_scores = {}
            if focus:
                p_scores = self.penalty_index.scores(grams(focus.group(1)))
                scores = {k: v + 2 * p_scores.get(k, 0) for k, v in scores.items()}
            amounts = re.findall(r"\d+(?:\.\d+)?\s*(?:万元|元)", question)
            matches = {}
            if amounts:
                matches = {k: sum(a.replace(" ", "") in (self.nodes[k].props.get("penalty", "").replace(" ", "")) for a in amounts)
                           for k in scores}
                bonus = max(scores.values(), default=0) + 1
                scores = {k: v + bonus * matches[k] for k, v in scores.items()}
            requested = {w for words in element_keywords().values() for w in words if len(w) >= 2 and w in question}
            # 并列事实须由事实字段满足，不能靠处罚引文列举的其他违法行为凑齐。
            coverage = {k: sum(w in (self.nodes[k].props.get("facts") or "") for w in requested)
                        for k in scores} if len(requested) >= 2 else {}
            ranked = sorted(scores, key=lambda k: (matches.get(k, 0), coverage.get(k, 0), p_scores.get(k, 0), scores[k]), reverse=True)
            return [self.nodes[k] for k in ranked[:limit]]
        else:
            scores = self.index.scores(grams(question))
        return [self.nodes[k] for k in sorted(scores, key=lambda k: -scores[k])
                if self.nodes[k].type == kind][:limit]

    def passages_for(self, nid: str, question: str, budget: int = 1700, *, expand_aliases: bool = True):
        rows = self.passages.get(nid, [])
        if not rows:
            return []
        scores = BM25({str(i): grams(r["text"]) for i, r in enumerate(rows)}).scores(grams(expand_query(question) if expand_aliases else question))
        order = sorted(range(len(rows)), key=lambda i: -scores.get(str(i), 0))
        chosen = []
        # 优先问到的具体事实，再补原因与经过；不以是否已抽出管理环节筛掉技术原因。
        for i in order[:3]:
            if scores.get(str(i), 0):
                chosen.append(i)
        for role in ("cause", "narrative"):
            i = next((i for i in order if rows[i].get("locator", {}).get("role") == role), None)
            if i is not None and i not in chosen:
                chosen.append(i)
        out = []
        remaining = budget
        for i in chosen:
            row = rows[i]
            body = excerpt(row["text"], question, min(650, remaining))
            if len(body) > remaining:
                continue
            out.append({"锚点": row["anchor_id"], "段落": row.get("locator", {}).get("label"), "原文": body})
            remaining -= len(body)
            if remaining < 100:
                break
        return out
