"""违法情形认定（D2）：给一段事实和行为日期，找出当时有效、被违反的条款，并给出罚则与相似案例。

不依赖大模型，三路证据在图谱上合并：
  1. 条文匹配：事实与“当天有效、对该行业适用”的条文（及其已整理的义务）做文字匹配；
  2. 案例类比：找到事实最相近的历史处罚案例，看政府当时认定它们违反了哪些条款（执法文书远程监督）；
  3. 跨版本迁移：历史案例引用的是已废止的旧规定时，用已确认的 corresponds_to 或按条文相似度现算的对应关系迁移到现行文件，
     旧规定下积累的案例因此能继续为新规定下的认定服务。
开启日期筛选时，候选条款限于行为日期当天有效的文件。
"""
from __future__ import annotations

import calendar
import datetime as dt
import math
import re
from collections import Counter, defaultdict
from typing import Any

from ..onto.schema import tag_elements
from ..store import Edge, Store, valid_on
from .scope import scope_reason


def grams(text: str) -> list[str]:
    out: list[str] = []
    for seg in re.findall(r"[一-鿿]+|[A-Za-z0-9.]+", text or ""):
        if seg[0].isascii():
            out.append(seg.lower())
        else:
            out.extend(seg[i:i + 2] for i in range(len(seg) - 1))
            out.extend(seg[i:i + 3] for i in range(len(seg) - 2))
    return out


class BM25:
    def __init__(self, docs: dict[str, list[str]]) -> None:
        self.tf = {k: Counter(v) for k, v in docs.items()}
        self.len = {k: len(v) for k, v in docs.items()}
        self.avg = (sum(self.len.values()) / len(docs)) if docs else 1.0
        df: Counter[str] = Counter()
        for tf in self.tf.values():
            df.update(tf.keys())
        n = len(docs)
        self.idf = {g: math.log(1 + (n - c + 0.5) / (c + 0.5)) for g, c in df.items()}

    def scores(self, query: list[str]) -> dict[str, float]:
        q = Counter(query)
        out: dict[str, float] = {}
        for k, tf in self.tf.items():
            s = 0.0
            for g in q:
                f = tf.get(g)
                if f:
                    s += self.idf[g] * f * 2.2 / (f + 1.2 * (0.25 + 0.75 * self.len[k] / self.avg))
            if s > 0:
                out[k] = s
        return out


def article_of(node_id: str) -> str:
    """条款节点 → 它所在的“条”：MEM13-2023#A19.P1.I1 → MEM13-2023#A19；带 @日期 的修订版同理。"""
    doc, no = node_id.split("#", 1)
    return f"{doc}#{no.split('@')[0].split('.')[0]}"


_NOT_DUTY = re.compile(r"罚款|自\d{4}年\d{1,2}月\d{1,2}日起施行|为了.{2,40}制定本(法|规定|办法)|本(法|规定|办法)所称|适用本(法|规定|办法)")
_STATUTE_KINDS = {"法律", "规章", "行政法规", "地方规章"}


class ViolationEngine:
    def __init__(self, store: Store, exemplar_ids: set[str] | None = None, *, k: int = 8, tau: float = 0.6,
                 use_exemplars: bool = True, use_alignment: bool = True, date_filter: bool = True) -> None:
        self.store, self.k, self.tau = store, k, tau
        self.use_exemplars, self.use_alignment, self.date_filter = use_exemplars, use_alignment, date_filter
        self.docs = {d.node_id.removeprefix("DOC."): d for d in store.nodes("Document") if d.props.get("kind") in _STATUTE_KINDS}
        self.boundaries = {key: {b for b in (doc.valid_from, doc.valid_to) if b} for key, doc in self.docs.items()}
        # 每个“条”的文字：条文 + 条下已整理的义务
        self.article_text: dict[str, str] = {}
        self.article_elements: dict[str, set[str]] = {}
        ob_by_article: dict[str, list[Any]] = defaultdict(list)
        for ob in store.nodes("Obligation", status="confirmed"):
            ob_by_article[article_of(f"{ob.props['doc']}#{ob.props['clause']}")].append(ob)
        self.ob_by_article = ob_by_article
        for n in store.nodes("Clause"):
            doc = n.node_id.split("#")[0]
            if doc not in self.docs:
                continue
            # 修改决定可能只替换或废止一款，整部法律的生效日保持不变。
            parent = self.docs[doc]
            self.boundaries[doc].update(b for b in (n.valid_from, n.valid_to)
                                        if b and valid_on(parent.valid_from, parent.valid_to, b))
            if n.props.get("kind") == "article" and "@" not in n.node_id:
                obs = ob_by_article.get(n.node_id, [])
                text = n.props.get("text", "")
                self.article_text[n.node_id] = text + " " + " ".join(o.props["summary"] for o in obs)
                els = {o.props["element"] for o in obs}
                if not els:
                    tags = tag_elements(text)
                    els = {e for e, c in tags.items() if c == max(tags.values())} if tags else set()
                self.article_elements[n.node_id] = els
        # 候选只取“规定了义务”的条：排除罚则、施行日期、立法目的、定义和适用范围
        self.duty_articles = {a for a, t in self.article_text.items() if a in ob_by_article or not _NOT_DUTY.search(t[:400])}
        # 历史案例
        self.ex_facts: dict[str, str] = {}
        self.ex_violates: dict[str, list[str]] = {}
        self.ex_basis: dict[str, list[str]] = {}
        for pc in store.nodes("PenaltyCase"):
            if exemplar_ids is not None and pc.node_id not in exemplar_ids:
                continue
            v = [e.dst for e in store.edges(src=pc.node_id, rel="violates")]
            if not v or not pc.props.get("facts"):
                continue
            self.ex_facts[pc.node_id] = pc.props["facts"]
            self.ex_violates[pc.node_id] = v
            self.ex_basis[pc.node_id] = [e.dst for e in store.edges(src=pc.node_id, rel="cites_basis")]
        self.ex_index = BM25({k: grams(v) for k, v in self.ex_facts.items()})
        self._align_cache: dict[tuple[str, str], tuple[str, float] | None] = {}

    # ------------------------------------------------------------------ 适用范围
    def applicable_docs(self, date: str | None, industry: str | None) -> list[str]:
        out = []
        for doc_id, d in self.docs.items():
            if self.date_filter and not valid_on(d.valid_from, d.valid_to, date):
                continue
            if scope_reason(d, industry):
                continue
            out.append(doc_id)
        return sorted(out)

    def resolve_date(self, supplied: str | None, facts: str, industry: str | None,
                     today: str | None) -> tuple[str, str]:
        """保留输入精度，只在用户给出的时间段内部发生文件换版时提示。"""
        from ..pack import _DATE, _ISO, parse_date

        explicit = (supplied or "").strip()
        if re.fullmatch(r"(?:19|20)\d{2}", explicit):
            explicit += "年"
        for source in (explicit, facts):
            day = parse_date(source)
            if day:
                break
        else:
            day = today or dt.date.today().isoformat()
            why = "行为日期无法解析" if explicit else "未提供行为日期"
            return day, f"{why}，按 {day} 当天有效的规定检索。"

        match = _ISO.search(source) or _DATE.search(source)
        if match.group(3):
            return day, ""
        year, month = int(match.group(1)), match.group(2)
        first = dt.date(year, int(month) if month else 1, 1)
        last_month = int(month) if month else 12
        last = dt.date(year, last_month, calendar.monthrange(year, last_month)[1])
        changes = {}
        for key, doc in self.docs.items():
            if scope_reason(doc, industry):
                continue
            for boundary in self.boundaries[key]:
                if first.isoformat() < boundary <= last.isoformat():
                    changes.setdefault(boundary, []).append(doc.label)
        notes = []
        for boundary, names in sorted(changes.items()):
            d = dt.date.fromisoformat(boundary)
            notes.append(f"日期不完整，{d.year}年{d.month}月{d.day}日前后规定不同（{'、'.join(names)}），请补充具体行为日期。")
        return day, "".join(notes)

    # ------------------------------------------------------------------ 跨版本条款对齐
    def align(self, old_article: str, target_docs: list[str]) -> tuple[str, float] | None:
        """旧条款在目标文件里对应哪一条：优先用图谱里已确认的 corresponds_to；没有就按条文相似度现算。"""
        key = (old_article, ",".join(target_docs))
        if key in self._align_cache:
            return self._align_cache[key]
        best: tuple[str, float] | None = None
        for e in self.store.edges(src=old_article, rel="corresponds_to") + self.store.edges(dst=old_article, rel="corresponds_to"):
            other = e.dst if e.src == old_article else e.src
            if e.status == "confirmed" and other.split("#")[0] in target_docs:
                best = (other, 1.0)
        if best is None and old_article in self.article_text:
            old_kind = self.docs[old_article.split("#")[0]].props.get("kind")
            cands = {a: grams(t) for a, t in self.article_text.items()
                     if a.split("#")[0] in target_docs and a in self.duty_articles
                     and self.docs[a.split("#")[0]].props.get("kind") == old_kind}
            if cands:
                sc = BM25(cands).scores(grams(self.article_text[old_article]))
                if sc:
                    a, s = max(sc.items(), key=lambda x: x[1])
                    self_score = BM25({old_article: grams(self.article_text[old_article])} | cands).scores(
                        grams(self.article_text[old_article])).get(old_article, 1.0)
                    rel = s / self_score if self_score else 0.0
                    shared = self.article_elements.get(old_article, set()) & self.article_elements.get(a, set())
                    if rel >= 0.18 and (shared or rel >= 0.35):
                        best = (a, round(rel, 3))
        self._align_cache[key] = best
        return best

    # ------------------------------------------------------------------ 认定
    def determine(self, facts: str, date: str | None, industry: str | None = None, top: int = 3,
                  exclude: set[str] | None = None) -> dict[str, Any]:
        docs = self.applicable_docs(date, industry)
        cands = {a: grams(t) for a, t in self.article_text.items() if a.split("#")[0] in docs and a in self.duty_articles}
        q = grams(facts)
        lex = BM25(cands).scores(q) if cands else {}
        votes: dict[str, float] = defaultdict(float)
        support: dict[str, list[tuple[str, float, str]]] = defaultdict(list)
        if self.use_exemplars and self.ex_facts:
            sims = {k: v for k, v in self.ex_index.scores(q).items() if not exclude or k not in exclude}
            top_ex = sorted(sims.items(), key=lambda x: (-x[1], x[0]))[: self.k]
            smax = top_ex[0][1] if top_ex else 1.0
            for ex, s in top_ex:
                w = s / smax
                for c in {article_of(c) for c in self.ex_violates[ex]}:
                    if c in cands:
                        votes[c] += w
                        support[c].append((ex, round(w, 3), "同一条款"))
                    elif self.use_alignment:
                        al = self.align(c, docs)
                        if al:
                            votes[al[0]] += w * min(1.0, 0.5 + al[1])
                            support[al[0]].append((ex, round(w, 3), f"由 {c} 对齐而来（相似度 {al[1]}）"))
        lmax = max(lex.values(), default=1.0) or 1.0
        vmax = max(votes.values(), default=1.0) or 1.0
        score = {a: lex.get(a, 0.0) / lmax + votes.get(a, 0.0) / vmax for a in set(lex) | set(votes)}
        ranked = sorted(score.items(), key=lambda x: (-x[1], x[0]))   # 同分按条款编号排，结果不随哈希种子变
        chosen = [a for a, s in ranked[:top] if ranked and s >= self.tau * ranked[0][1]]
        return {
            "date": date, "documents": docs, "ranked": [(a, round(s, 3)) for a, s in ranked[:10]],
            "violations": [self._explain(a, score[a], lex.get(a, 0.0) / lmax, votes.get(a, 0.0) / vmax, support.get(a, []), date, docs)
                           for a in chosen],
        }

    def _explain(self, article: str, score: float, lex: float, vote: float, support: list[tuple[str, float, str]],
                 date: str | None, docs: list[str]) -> dict[str, Any]:
        node = self.store.get_node(article)
        obs = self.ob_by_article.get(article, [])

        def basis_applies(anchor: str) -> bool:
            if anchor.partition("#")[0] not in docs:
                return False
            n = self.store.get_node(anchor)
            return n is not None and valid_on(n.valid_from, n.valid_to, date)

        basis = sorted({e.dst for o in obs for e in self.store.edges(src=o.node_id, rel="penalized_by", on_date=date)
                        if basis_applies(e.dst)})
        learned: Counter[str] = Counter()
        for ex, _, _ in support:
            for b in self.ex_basis.get(ex, []):
                if basis_applies(b):
                    learned[b] += 1
        return {
            "clause": article, "label": node.label if node else article, "text": (node.props.get("text") if node else "") or "",
            "elements": sorted(self.article_elements.get(article, set())),
            "obligations": [{"id": o.node_id, "summary": o.props["summary"]} for o in obs],
            "score": round(score, 3), "evidence": {"条文匹配": round(lex, 3), "案例类比": round(vote, 3)},
            "penalty_basis": basis, "penalty_basis_from_cases": [b for b, _ in learned.most_common(3)],
            "similar_cases": [{"case": ex, "weight": w, "how": how, "facts": self.ex_facts[ex][:120]} for ex, w, how in
                              sorted(support, key=lambda x: (-x[1], str(x[0])))[:3]],
        }


def propose_alignments(store: Store, old_doc: str, new_doc: str) -> list[Edge]:
    """为两份文件生成条款对齐候选（corresponds_to，status=candidate，待人确认）。"""
    eng = ViolationEngine(store, exemplar_ids=set(), use_exemplars=False, date_filter=False)
    edges = []
    for a in sorted(eng.article_text):
        if a.split("#")[0] == old_doc and a in eng.duty_articles:
            al = eng.align(a, [new_doc])
            if al:
                edges.append(Edge(a, "corresponds_to", al[0], {"score": al[1], "basis": "条文相似度 + 管理环节一致"},
                                  status="candidate", origin="rule", confidence=al[1]))
    return edges
