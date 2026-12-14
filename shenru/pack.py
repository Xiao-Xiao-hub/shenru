"""依据包：一次调用，把回答一个法规问题所需的依据全部取齐。

为什么要有它：细粒度工具（kg_search → cite → kg_node → cite）要模型连走四五步，每一步都可能走错；
8–9B 的本地模型在 Nexent 的代码式运行里，步数一多就容易重复调用或收不了尾（实测见 docs/nexent-集成记录.md）。
这里把“检索、取原文、查有效期、顺着罚则关系找处罚、找案例、看适用范围”这些确定的事在程序里一次做完，
模型只负责理解问题和组织回答。细粒度工具仍然保留，供需要逐步探索时使用。

返回内容全部来自图谱和原文锚点，不生成任何文字结论。
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
from typing import TYPE_CHECKING, Any

from .store import Node, scope_text, valid_on
from .onto.schema import element_keywords, load as load_schema
from .pack_evidence import QUERY_ALIASES, CaseEvidence, case_intent, expand_query, excerpt, industry_text

if TYPE_CHECKING:
    from .api import Service

# 开关用于第三轮逐类消融；默认配置由冻结实验决定，其他工具不读取。
RULES = ("aliases", "aspects", "sections", "cases", "penalty_parent", "temporal",
         "budget", "children", "definitions", "forms", "document_focus", "required_matching")
DEFAULT_DISABLED: frozenset[str] = frozenset({"definitions", "forms"})

NORM_TYPES = ("Obligation", "Clause", "Threshold")
CASE_TYPES = ("Incident", "PenaltyCase")
SEVERITY_CN = {"blocking": "否决项", "major": "整改项", "minor": "记录项"}
TABLE_CN = {"gas_alarm_mgm3": ("有毒有害气体报警值（质量浓度）", "mg/m³"), "gas_alarm_ppm": ("有毒有害气体报警值（换算为体积比）", "ppm")}

_DATE = re.compile(r"((?:19|20)\d{2})\s*年\s*(?:(\d{1,2})\s*月)?\s*(?:(\d{1,2})\s*[日号])?")
_ISO = re.compile(r"((?:19|20)\d{2})[-/.](\d{1,2})(?:[-/.](\d{1,2}))?")
_TEMPORAL = re.compile(r"以前|原来|旧版|旧规|旧表|之前|此前|当时|那时|那年|变化|不同|区别|修改|修订|修正|废止|替代|取代|新旧|对比|相比|沿用|还适用|还有效|过渡|衔接")
_CASE = re.compile(r"事故|案例|处罚过|被罚|罚过|教训|伤亡|死亡|遇难|出过事|出事|通报|调查报告|先例|例子")
def _plain(value: Any) -> Any:
    """案例卡片里的列表（多条调查认定、多段原文）写成带序号的句子，不把 Python 的列表写法原样交给模型和使用者。"""
    if not isinstance(value, list):
        return value
    return " ".join(f"（{i}）" + ("，".join(f"{k}：{v}" for k, v in x.items()) if isinstance(x, dict) else str(x))
                    for i, x in enumerate(value, 1))


_INDUSTRY = re.compile(r"危险化学品|危化品|化工|医药|制药|船舶|市政|建筑施工|建筑工地|农业|养殖|矿山|煤矿|电力|燃气|环卫|物业")
_NOT_GONGMAO = {"危险化学品", "危化品", "化工", "医药", "制药", "船舶", "市政", "建筑施工", "建筑工地", "农业", "养殖", "矿山", "煤矿", "电力", "燃气", "环卫", "物业"}
_PENALTY = re.compile(r"罚|处罚|责任|后果|怎么处理|追究|停产|整顿")
_JOIN = re.compile(r"以及|并且|同时|还有|分别|和|与|及|、|，|；|。|？|但|之后|然后")
_NUMBER = re.compile(r"多少|几|数值|限值|浓度|含量|ppm|电压|分钟|多久|报警|不大于|不应小于", re.I)
_CASE_ANSWER = re.compile(r"案例|举.*例|出过|发生过|教训|调查.{0,8}(发现|认定|问题)|被罚|罚过")
_INSTANCE = re.compile(r"(获赔|赔偿).*(多少钱|多少元|具体金额)|下次.*(检查|监管).*(什么时候|何时|具体日期)")


def split_penalty(text: str) -> list[str]:
    """只拆原文已有的分号和人员处罚；人员罚款继承所在分句条件，绝不补造五档。"""
    lead = re.split(r"\n\s*[（(][一二三四五六七八九十]+[）)]", text.strip(), maxsplit=1)[0]
    parts = [p.strip().rstrip("：:。") for p in re.split(r"[；;]", lead) if p.strip()]
    out = []
    for part in parts:
        m = re.search(r"[，,]((?:对)?其直接负责的主管人员和其他直接责任人员.+)", part)
        if not m:
            out.append(part)
            continue
        unit, person = part[:m.start()], m.group(1)
        condition = re.match(r"((?:逾期未改正|情节严重|构成犯罪)的[，,])", part)
        if condition:
            person = condition.group(1) + person
        else:
            # 独立阅读仍须知道与前句相同的违法条件。
            person = "对上述违法行为，" + person
        out.extend((unit, person))
    return out or [text.strip()]


def split_aspects(question: str, *, expand_aliases: bool = True) -> list[tuple[str, str]]:
    """本体词表识别环节；并列/转折/顺序连接词拆事项，最多六个方面。

    屏蔽设备复合词中的“检测”、防护用品中的“隔离”等嵌套命中。
    穿戴、气检、低报/高报是口语别名；完整流程从已识别的检测环节展开其后步骤。
    """
    masked = re.sub(r"隔离式|检测报警仪|气体检测仪|气检仪|应急救援预案", "设备设施", question)
    kws = element_keywords()
    aliases = {"个体防护": ["穿戴", "佩戴", "身上"], "气体检测": ["气检", "复测"],
               "设备设施": ["报警值", "低报", "高报", "气瓶"], "通风": ["透气"]}
    for e, words in kws.items():
        aliases.setdefault(e, []).extend(k for k, v in QUERY_ALIASES.items() if any(w in v for w in words))
    if not expand_aliases:
        aliases = {}
    hits = {e: [k for k in dict.fromkeys(words + aliases.get(e, [])) if k in masked]
            for e, words in kws.items()}
    hits = {e: words for e, words in hits.items() if words}
    tail = question.rstrip("。！？?").rsplit("。", 1)[-1]
    # 逗号后的转折仍属于同一事实；别名在原句位置参与匹配，不把追加词当独立方面。
    segments = [s.strip() for s in re.split(r"[。；？！?、]|以及|并且|同时|分别|与|和", question) if s.strip()]
    tail_segments = [s.strip() for s in re.split(r"[；？！?、]|以及|并且|同时|分别|与|和", tail) if s.strip()]
    aspects = []
    for e, words in hits.items():
        direct = [s for s in tail_segments if any(k in s for k in words)]
        matching = direct or [s for s in segments if any(k in s for k in words)]
        # 同一环节只有完整疑问句并列时再分（例如两个风口布置问题）。
        queries = matching if len(matching) > 1 and all(re.search(r"怎么|如何|多少|什么|能否|是否", s) for s in matching) else ["，".join(matching) or question]
        for q in queries:
            aspects.append((e, f"{e} {q}"))
    if re.search(r"完整流程|全过程|全部步骤|后续流程", question) and "气体检测" in hits:
        for e in ("环境判定", "通风", "气体检测", "个体防护", "进入确认"):
            if not any(x[0] == e for x in aspects):
                aspects.append((e, f"{e} {question}"))
    return aspects[:6]


def parse_date(text: str | None) -> str | None:
    """把“2022年5月”“2022-05”“2022.5.3”这类写法变成 YYYY-MM-DD；只有年份时取年中（7 月 1 日），只有年月时取 1 日。"""
    if not text:
        return None
    m = _ISO.search(text) or _DATE.search(text)
    if not m:
        return None
    y, mo, d = m.group(1), m.group(2), m.group(3)
    try:
        return _dt.date(int(y), int(mo) if mo else 7, int(d) if d else 1).isoformat()
    except ValueError:
        return None


def _cut(text: str | None, n: int, more: str = "…（原文较长，已截断，可用 cite 取全文）") -> str:
    t = re.sub(r"[ \t]+", " ", (text or "").strip())
    return t if len(t) <= n else t[:n].rstrip() + more


def fit_budget(out: dict[str, Any], limit: int = 8500) -> dict[str, Any]:
    """极端长包按整条证据退让；未展开原文必须显式要求补取，不截断处罚条件。"""
    size = lambda: len(json.dumps(out, ensure_ascii=False))
    if size() <= limit:
        return out
    for case in out.get("相关案例", []):
        for key in ("事实", "处罚", "事实与原因原文", "调查认定的问题（候选，机器从报告里摘出，未逐条人工确认）"):
            case.pop(key, None)
    if size() <= limit:
        return out
    checklist = out["作答要点"]
    checklist["可以补充"] = []
    out = {"问题": _cut(out.get("问题", ""), 300, "…"), "检索日期": out.get("检索日期"),
           "作答要点": checklist, "需补取原文": [],
           "下一步": "必须写中的原文照实使用；需补取原文中的锚点请先调用 cite 取全文，不能把未展开理解为没有规定。"}
    while size() > limit and checklist["必须写"]:
        line = checklist["必须写"].pop()
        for anchor in re.findall(r"【([^】]+)】", line):
            if anchor not in out["需补取原文"]:
                out["需补取原文"].append(anchor)
    while size() > limit and out["需补取原文"]:
        out["需补取原文"].pop()
        out["范围提示"] = "单次问题涉及的依据超过返回容量，请分方面继续检索后再作答。"
    return out if size() <= limit else {}


class Pack:
    def __init__(self, svc: "Service") -> None:
        self.svc = svc
        configured = getattr(svc, "pack_disabled_rules", None)
        self.disabled = set(configured if configured is not None else DEFAULT_DISABLED)
        self.disabled.update(filter(None, os.environ.get("SHENRU_PACK_DISABLE", "").split(",")))
        self.store = svc.store
        self.semantic = False
        self.semantic_config = {}
        self._element_anchors: dict[str, set[str]] = {}
        for o in self.store.nodes("Obligation"):
            self._element_anchors.setdefault(o.props.get("element", ""), set()).add(self._anchor(o))

    def enabled(self, rule: str) -> bool:
        return rule not in self.disabled

    def _expand(self, question: str) -> str:
        return expand_query(question) if self.enabled("aliases") else question

    def _aspects(self, question: str) -> list[tuple[str, str]]:
        return split_aspects(question, expand_aliases=self.enabled("aliases")) if self.enabled("aspects") else []

    @staticmethod
    def _pack_anchors(out: dict[str, Any]) -> set[str]:
        """从最终包取得已展示的锚点，追加内容不得重复它们。"""
        text = json.dumps(out, ensure_ascii=False)
        return (set(re.findall(r"【([^】]+)】", text)) | set(re.findall(r'"锚点": "([^"]+)"', text))
                | set(out.get("需补取原文", [])))

    def _structural_neighbors(self, anchor: str, day: str) -> list[Node]:
        """仅按 part_of 的真实父子、同父并列关系取得相邻条款，不按文字猜测。"""
        node = self.store.get_node(anchor)
        if node is None:
            return []
        found: dict[str, Node] = {}
        parents = [self.store.get_node(e.dst) for e in self.store.edges(src=node.node_id, rel="part_of")]
        children = [self.store.get_node(e.src) for e in self.store.edges(dst=node.node_id, rel="part_of")]
        for child in children:
            if child and child.type == "Clause" and valid_on(child.valid_from, child.valid_to, day):
                found[child.node_id] = child
        for parent in (p for p in parents if p):
            siblings = sorted((self.store.get_node(e.src) for e in self.store.edges(dst=parent.node_id, rel="part_of")),
                              key=lambda n: [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", n.node_id if n else "")])
            siblings = [n for n in siblings if n and n.type == "Clause" and valid_on(n.valid_from, n.valid_to, day)]
            if len(siblings) > 3 and node in siblings:
                pos = siblings.index(node)
                siblings = siblings[max(0, pos - 1):pos] + siblings[pos + 1:pos + 2]
            for sibling in siblings:
                if sibling.node_id != node.node_id:
                    found[sibling.node_id] = sibling
        return [found[k] for k in sorted(found)]

    def _finalize_budget(self, out: dict[str, Any], budget: int, force: bool) -> dict[str, Any]:
        """沿用原包的裁切次序。"""
        if budget == 2:
            return {}
        if not force and not self.enabled("budget"):
            return out
        cards = out.get("规定", [])
        checklist = out["作答要点"]
        while checklist["可以补充"] and len(json.dumps(out, ensure_ascii=False)) > budget:
            checklist["可以补充"].pop()
        if len(json.dumps(out, ensure_ascii=False)) > budget:
            for card in cards:
                card["原文"] = _cut(card["原文"], 120)
        if len(json.dumps(out, ensure_ascii=False)) > budget:
            for key in list(out):
                if key.startswith("同一管理环节"):
                    out.pop(key)
            for case in out.get("相关案例", [])[1:]:
                for key in ("事实", "处罚", "事实与原因原文", "调查认定的问题（候选，机器从报告里摘出，未逐条人工确认）"):
                    case.pop(key, None)
        if len(json.dumps(out, ensure_ascii=False)) > budget:
            for card in cards:
                for key in ("原文", "所在条文开头", "违反后的罚则", "要求", "责任主体"):
                    card.pop(key, None)
        return fit_budget(out, budget)

    # ---------------------------------------------------------------- 小工具
    def _asset(self, anchor: str) -> dict[str, Any]:
        return self.store.get_asset(anchor.split("@")[0].split("#")[0]) or {}

    def _source(self, anchor: str) -> str:
        """人读的出处写法：《文件名》（文号）第×条。"""
        node = self.store.get_node(anchor)
        a = self.store.get_anchor(anchor.split("@")[0]) or {}
        asset = self._asset(anchor)
        title = asset.get("title") or anchor.split("#")[0]
        loc = (a.get("locator") or {}).get("label") or ""
        if not loc and node is not None:
            loc = node.label.replace(title, "").strip()
        no = asset.get("doc_no")
        head = f"《{title}》" + (f"（{no}）" if no and no not in title else "")
        return f"{head}{loc}"

    def _validity(self, n: Node | None, anchor: str, date: str) -> str:
        asset = self._asset(anchor)
        vf = (n.valid_from if n else None) or asset.get("effective_from")
        vt = (n.valid_to if n else None) or asset.get("effective_to")
        s = f"{vf or '…'} 起施行" + (f"，{vt} 止" if vt else "，现行有效")
        if not valid_on(vf, vt, date):
            s += f"（{date} 当天" + ("尚未施行" if vf and date < vf else "已失效") + "）"
        return s

    @staticmethod
    def _article_id(anchor: str) -> str:
        """条一级的编号：MEM13-2023#A21.P1.I1 → MEM13-2023#A21；GB46768-2025#5.9.1.c → GB46768-2025#5.9.1。"""
        doc, _, loc = anchor.split("@")[0].partition("#")
        m = re.match(r"A\d+", loc)
        return f"{doc}#{m.group(0)}" if m else f"{doc}#{re.sub(r'\.[a-z](\.\d+)?$', '', loc)}"

    def _related_docs(self, doc_ids: set[str]) -> set[str]:
        """同一部规定的各个版本，以及与它们有替代关系的规定（如 59 号令 ↔ 13 号令）。"""
        docs = {d.node_id.removeprefix("DOC."): d for d in self.store.nodes("Document")}
        out = set(doc_ids)
        for _ in range(3):
            fams = {docs[d].props.get("family") for d in out if d in docs and docs[d].props.get("family")}
            grow = {k for k, d in docs.items() if d.props.get("family") in fams}
            for d in list(out | grow):
                for e in self.store.edges(src=f"DOC.{d}", rel="supersedes") + self.store.edges(dst=f"DOC.{d}", rel="supersedes"):
                    grow |= {e.src.removeprefix("DOC."), e.dst.removeprefix("DOC.")}
            if grow <= out:
                break
            out |= grow
        return out

    def _scope_clause(self, doc_id: str) -> str | None:
        """一份文件里写适用范围的那一条（规章一般是第二条，标准是第 1 章“范围”）。"""
        for loc in ("A2", "A3", "1", "A1", "说明"):
            n = self.store.get_node(f"{doc_id}#{loc}")
            if n is not None and re.search(r"适用|范围", n.props.get("text") or ""):
                return n.node_id
        return None

    def _article_of(self, anchor: str) -> Node | None:
        """一个款、项所在的整条（罚则的处罚幅度通常写在条的开头，只取项会丢掉金额）。"""
        cur = self.store.get_node(anchor)
        for _ in range(4):
            if cur is None or cur.props.get("kind") in ("article", "clause", "section", None):
                return cur
            up = [e.dst for e in self.store.edges(src=cur.node_id, rel="part_of")]
            if not up:
                return cur
            cur = self.store.get_node(up[0])
        return cur

    def _clause_card(self, anchor: str, date: str, ob: Node | None = None, with_penalty: bool = False) -> dict[str, Any]:
        node = self.store.get_node(anchor)
        a = self.store.get_anchor(anchor.split("@")[0]) or {}
        text = (node.props.get("text") if node else None) or a.get("text") or ""
        card: dict[str, Any] = {"出处": self._source(anchor), "锚点": anchor, "有效期": self._validity(node, anchor, date)}
        if ob is not None:
            card["要求"] = ob.props.get("summary")
            card["责任主体"] = ob.props.get("subject")
            card["等级"] = SEVERITY_CN.get(ob.props.get("severity"), ob.props.get("severity"))
            if ob.status != "confirmed":
                card["状态"] = "待确认（尚未经人工确认的候选知识）"
        card["原文"] = _cut(text, 320)
        if node is not None and node.props.get("kind") in ("item", "para") and len(text) < 120:
            up = self._article_of(anchor)
            if up is not None and up.node_id != anchor:
                lead = (up.props.get("text") or "").split("\n")[0]
                if lead and lead not in text:
                    card["所在条文开头"] = _cut(lead, 160)
        if node is not None:
            newer = [self.store.get_node(e.src) for e in self.store.edges(dst=anchor, rel="supersedes")]
            newer = [x for x in newer if x]
            if newer:
                card["注意"] = f"本条已被修改，修改后的版本 {newer[0].node_id} 自 {newer[0].valid_from} 起施行"
        if with_penalty and ob is not None and ob.props.get("penalty"):
            card["违反后的罚则"] = self._penalty_card(f"{ob.props['doc']}#{ob.props['penalty']}", date)
        return card

    def _penalty_card(self, anchor: str, date: str) -> dict[str, Any]:
        art = self._article_of(anchor)
        node = self.store.get_node(anchor)
        out = {"出处": self._source(anchor), "锚点": anchor}
        if art is not None and art.node_id != anchor:
            out["整条原文"] = _cut(art.props.get("text"), 420)
        else:
            out["原文"] = _cut((node.props.get("text") if node else None) or "", 420)
        return out

    @staticmethod
    def _anchor(n: Node) -> str:
        return f"{n.props.get('doc')}#{n.props.get('clause')}" if n.type == "Obligation" else n.node_id

    def _aspect_matches(self, n: Node, element: str) -> bool:
        if n.type == "Obligation":
            return n.props.get("element") == element
        anchor = self._anchor(n)
        return any(anchor == a or anchor.startswith(a + ".") or a.startswith(anchor + ".")
                   for a in self._element_anchors.get(element, ()))

    def _section_complements(self, anchor: str, day: str) -> list[Node]:
        """短小节保留并列要求；较长小节仅补准入前提，不扩展到整章。"""
        n = self._article_of(anchor)
        if n is None or n.props.get("kind") != "clause":
            return []
        parents = self.store.edges(src=n.node_id, rel="part_of")
        parent = self.store.get_node(parents[0].dst) if parents else None
        if parent is None or parent.props.get("kind") != "section":
            return []
        children = [self.store.get_node(e.src) for e in self.store.edges(dst=parent.node_id, rel="part_of")]
        children = [c for c in children if c and c.props.get("kind") == "clause" and valid_on(c.valid_from, c.valid_to, day)]
        if len(children) <= 3 and sum(len(c.props.get("text", "")) for c in children) <= 400:
            return [c for c in children if c.node_id != n.node_id]
        def necessary(c):
            text = c.props.get("text", "")
            prerequisite = re.search(r"合格后方可|未经.{0,12}不得", text)
            short_duty = len(text) <= 30 and text.endswith("。") and "应" in text and not re.search(r"若|如果|当|存在|下列|之一|[:：]", text)
            return prerequisite or short_duty
        return [c for c in children if c.node_id != n.node_id and necessary(c)]

    def _sentence(self, anchor: str, text: str | None = None, *, complete_article: bool = False) -> str:
        node = self.store.get_node(anchor)
        if self.semantic and self.semantic_config.get("structure") and text is None:
            from .pack_semantic import structural_sentence
            return structural_sentence(self, anchor)
        if self.enabled("children") and complete_article and text is None and node and node.props.get("kind") == "para":
            parent = self._article_of(anchor)
            body = parent.props.get("text", "") if parent else ""
            if parent and len(body) <= 700 and not re.search(r"罚款|追究刑事责任|给予处分", body):
                anchor, node = parent.node_id, parent
        body = text if text is not None else (node.props.get("text", "") if node else "")
        if self.enabled("children") and text is None and node and node.props.get("kind") in ("clause", "item"):
            # 国标的 a)/b)/c) 单独存成节点，父节点往往只有“下列之一”的总起句。
            pending = [anchor]
            visited = {anchor}
            while pending:
                parent = pending.pop(0)
                children = [self.store.get_node(e.src) for e in self.store.edges(dst=parent, rel="part_of")]
                for child in sorted((c for c in children if c), key=lambda c: c.node_id):
                    if child.node_id in visited:
                        continue
                    visited.add(child.node_id)
                    pending.append(child.node_id)
                    fragment = child.props.get("text", "")
                    if fragment and fragment not in body:
                        body += "\n" + fragment
        # PDF 换行是排版，不改变数值、比较词及条件。
        body = re.sub(r"\s*\n\s*", "", body).strip()
        term = (node.props.get("title") or "") if node else ""
        return f"{self._source(anchor)}{('（' + term + '）') if term else ''}规定：“{body.rstrip('。')}”。【{anchor}】"

    def _penalty_owner(self, anchor: str) -> Node | None:
        """沿列项的父款、父条找完整处罚，不让单项事实丢失总起句，也不串到别款。"""
        cur = self.store.get_node(anchor)
        for _ in range(4 if self.enabled("penalty_parent") else 1):
            if cur is None:
                return None
            if re.search(r"罚款|追究刑事责任|给予处分", cur.props.get("text", "")):
                return cur
            parents = self.store.edges(src=cur.node_id, rel="part_of")
            cur = self.store.get_node(parents[0].dst) if parents else None
        return None

    def _penalty_points(self, anchor: str) -> list[str]:
        n = self.store.get_node(anchor)
        if n is None:
            return []
        # 款本身已有完整处罚时不能提升到整条，避免混入另一种违法行为。
        art = self._penalty_owner(anchor)
        if art is None:
            return []
        text = art.props.get("text", "")
        lead = re.split(r"\n\s*[（(][一二三四五六七八九十]+[）)]", text, maxsplit=1)[0]
        # 没有列项的多款整条不硬拆，调用者须传精确款。
        if "\n" in lead and n.node_id == art.node_id:
            return [self._sentence(anchor, text)]
        # 共用一次出处，条件仍逐分句保留，避免每个处罚档重复长文件名。
        points = [self._sentence(art.node_id, "；".join(split_penalty(lead)))]
        if n.props.get("kind") == "item":
            points.append(self._sentence(anchor))
        absent = [label for token, label in (("逾期", "逾期加重"), ("情节严重", "情节严重"), ("构成犯罪", "犯罪")) if token not in lead]
        if absent:
            points.append(f"上述{self._source(art.node_id)}罚则原文未列{'、'.join(absent)}独立档；这只说明本条表述，不代表其他适用条款或刑法责任被免除。【{art.node_id}】")
        return points

    def _checklist(self, out: dict[str, Any], question: str, day: str, norms: list[tuple[float, Node]],
                   named: list[dict[str, Any]], aspect_anchors: set[str], industry: str | None) -> dict[str, list[str]]:
        required: list[str] = []
        optional: list[str] = []
        cards = out["规定"]
        wanted = set(element_keywords()) & {e for e, _ in self._aspects(question)}
        if not wanted and self.enabled("aspects"):
            wanted = {e for e, words in element_keywords().items() if any(w in question for w in words)}
        selected = set(aspect_anchors) | {c["锚点"] for c in named}
        mentioned_docs = {f["编号"].removeprefix("DOC.") for f in out.get("涉及的文件", [])}
        top = norms[0][0] if norms else 0
        by_anchor = {self._anchor(n): (s, n) for s, n in reversed(norms)}
        # 原问题前两条是主依据；其余须与所问环节一致、相关度至少主命中的 70%。
        for i, card in enumerate(cards):
            score, n = by_anchor.get(card["锚点"], (0, None))
            if mentioned_docs and card["锚点"].split("#")[0] not in mentioned_docs:
                selected.discard(card["锚点"])
                continue
            matching = n and any(self._aspect_matches(n, e) for e in wanted)
            if i == 0 or (i < 3 and score >= top * .65) or (self.enabled("required_matching") and matching and score >= top * .72):
                selected.add(card["锚点"])
        if self.semantic:
            selected = {c["锚点"] for c in named} | {
                self._anchor(n) for score, n in norms[:8] if score >= self.semantic_config["threshold"]}
        want_penalty = bool(_PENALTY.search(question))
        pen_done: set[str] = set()
        for card in sorted(named + cards, key=lambda c: c["锚点"] not in selected):
            anchor = card["锚点"]
            target = required if anchor in selected else optional
            n = self.store.get_node(anchor)
            body = n.props.get("text", "") if n else card.get("原文", "")
            owner = self._penalty_owner(anchor) if want_penalty else None
            if owner:
                # 列项总起句及匹配的那一项；其余违法项不强制写入。
                if n and n.props.get("kind") in ("article", "para") and re.search(r"\n[（(]一[）)]", body):
                    item = next((x for _, x in norms if x.type == "Clause" and x.props.get("kind") == "item" and x.node_id.startswith(anchor + ".")), None)
                    pen_anchor = item.node_id if item else anchor
                else:
                    pen_anchor = anchor
                key = (self._penalty_owner(pen_anchor) or owner).node_id
                if key not in pen_done:
                    target.extend(self._penalty_points(pen_anchor))
                    pen_done.add(key)
                elif n and n.props.get("kind") == "item":
                    target.append(self._sentence(anchor))
            else:
                target.append(self._sentence(anchor, complete_article=not want_penalty and anchor not in {c["锚点"] for c in named}))
            if target is required and want_penalty:
                # 不依赖卡片中为了压缩而写的“同上”，从义务关系直接取精确罚则项。
                obs = [x for _, x in norms if x.type == "Obligation" and self._anchor(x) == anchor and x.props.get("penalty")]
                for ob in obs[:1]:
                    pa = f"{ob.props['doc']}#{ob.props['penalty']}"
                    owner = self._penalty_owner(pa)
                    pen_id = owner.node_id if owner else self._article_id(pa)
                    if pen_id not in pen_done:
                        required.extend(self._penalty_points(pa))
                        pen_done.add(pen_id)
                    else:
                        pn = self.store.get_node(pa)
                        if pn and pn.props.get("kind") == "item":
                            required.append(self._sentence(pa))
        for t in out.get("数值界限", []):
            anchor = ""
            ids = t["编号"] if isinstance(t["编号"], list) else [t["编号"]]
            node = self.store.get_node(ids[0])
            if node:
                anchor = f"{node.props['doc']}#附录C"
            line = f"{t['出处']}列出{t['项目']}的报警值为{t['数值']}；报警设定值不能替代进入条件的判定。" + (f"【{anchor}】" if anchor else "")
            (required if _NUMBER.search(question) else optional).append(line)
        # 相邻要求只在同一明确环节、原问题相关度仍足够时进入必须写。
        for key, rows in out.items():
            if key.startswith("同一管理环节"):
                for row in rows:
                    score, _ = by_anchor.get(row["锚点"], (0, None))
                    in_doc = not mentioned_docs or row["锚点"].split("#")[0] in mentioned_docs
                    target = required if in_doc and row["环节"] in wanted and score >= top * .72 else optional
                    target.append(self._sentence(row["锚点"], complete_article=not want_penalty))
        temporal = bool(parse_date(question) or _TEMPORAL.search(question) or day != self.svc.today)
        if temporal and self.enabled("temporal"):
            for card in (named + cards)[:2]:
                required.append(f"在{day}，{card['出处']}的时间状态是：{card['有效期']}。【{card['锚点']}】")
            for key, rows in out.items():
                if "当天不适用" in key:
                    for card in rows[:2]:
                        required.append(f"{card['出处']}在{day}不适用，不能用作当天依据；{card['有效期']}，原文为“{card['原文']}”。【{card['锚点']}】")
            for f in out.get("涉及的文件", []):
                required.append(f"《{f['名称']}》的版本信息为：" + "；".join(f"{k}：{v}" for k, v in f.items() if k not in ("名称", "编号", "适用行业", "不适用行业")) + "。")
            if _TEMPORAL.search(question):
                required.append("新旧文本对比只说明本条措辞的变化；本条未重复某项要求，不等于其他适用条款的相关义务已取消。")
        for card in out.get("修订决定的施行依据", []):
            required.append(f"修订时点依据：{card['出处']}规定“{card['原文']}”；在{day}的状态为{card['有效期']}。【{card['锚点']}】")
        if re.search(r"行业|适用|范围", question) or out.get("范围提示"):
            for line in out.get("适用范围", []):
                required.append(line + "。")
            required.extend(out.get("范围提示", []))
        for i, case in enumerate(out.get("相关案例", [])):
            details = "；".join(f"{k}：{_plain(v)}" for k, v in case.items() if k not in ("编号", "标题") and v is not None)
            line = f"《{case['标题']}》记录：{details}；案例仅作举例，调查认定中的候选内容尚待人工确认，不是法规要求。【{case['编号']}】"
            (required if (case_intent(question) or _CASE_ANSWER.search(question)) and i == 0 else optional).append(line)
        if out.get("没有找到"):
            parts = [s.rstrip("。；") for s in out.get("适用范围", []) + out.get("范围提示", [])]
            scope = "；".join(parts) + "。" if parts else ""      # 各条自带的句号去掉后再连接，避免出现“。；”
            required = ["知识库里没有找到能够回答“" + question + "”的规定及个案材料；本知识库以工贸企业有限空间作业为主要适用范围。" + scope + "不要补充知识库以外的法规名称、数值或做法。"]
            optional = []
        required = list(dict.fromkeys(required))
        optional = [s for s in dict.fromkeys(optional) if s not in required][:5]
        return {"必须写": required, "可以补充": optional}

    # ---------------------------------------------------------------- 主体
    def lookup(self, question: str, date: str | None = None, industry: str | None = None,
               today: str | None = None, queries: list[str] | None = None,
               budget: int = 8500) -> dict[str, Any]:
        """返回法规依据包。

        ``queries`` 是调用方拆出的 1--4 个检索点。它们只会补充依据，绝不替换
        原问题的检索结果；``budget`` 是整个返回 JSON 的字符上限。
        """
        if isinstance(budget, bool) or not isinstance(budget, int) or budget < 2:
            raise ValueError("budget 必须是至少为 2 的整数")
        if queries is not None:
            if not isinstance(queries, list) or not 1 <= len(queries) <= 4:
                raise ValueError("queries 必须是包含 1 到 4 条短语的字符串列表")
            if any(not isinstance(q, str) or not q.strip() for q in queries):
                raise ValueError("queries 中的每一项必须是非空字符串")
            queries = [q.strip() for q in queries]
        today = today or _dt.date.today().isoformat()
        given = parse_date(date)
        found = None if given else parse_date(question)
        day = given or found or today
        out: dict[str, Any] = {"问题": question,
                               "检索日期": day + ("（按调用时给的日期）" if given else "（从问题里识别出的日期）" if found else "（问题里没有日期，按今天）")}
        svc = self.svc
        reranker = getattr(svc, "reranker", None)
        if reranker is not None:
            from .pack_semantic import options, rerank_norms
            config = options(svc)
            try:
                raw = svc._rank(question, day, None)
                semantic_norms = rerank_norms(self, question, raw, config)
                self.semantic, self.semantic_config = True, config
            except Exception:
                semantic_norms = None  # 完整回退，不把重排分数与原分数混用。
        else:
            semantic_norms = None
        if self.semantic:
            self.disabled.update(("aliases", "aspects", "sections", "definitions", "required_matching"))
        query = self._expand(question)
        # 通用简称只用于限定文件族；生效日期仍由既有检索器过滤。
        if self.enabled("aliases") and "国标" in question and not re.search(r"GB\s*\d", question, re.I):
            query += " 《有限空间作业安全技术规范》"
        if self.enabled("aliases") and "专门规章" in question:
            query += " 《工贸企业有限空间作业安全规定》 《工贸企业有限空间作业安全管理与监督暂行规定》"
        ranked = raw if self.semantic else svc._rank(query, day, None)
        norms = semantic_norms if semantic_norms is not None else [(s, n) for s, n in ranked if n.type in NORM_TYPES]
        want_penalty = bool(_PENALTY.search(question))
        mentioned = svc._documents_mentioned(query, day)
        focused_hits: list[tuple[float, Node]] = []
        mentioned_docs = {f["编号"].removeprefix("DOC.") for f in mentioned
                          if any(k.endswith("是否有效") and v == "有效" for k, v in f.items())}
        if mentioned_docs and self.enabled("document_focus"):
            focused = [(s, n) for s, n in norms if (n.props.get("doc") if n.type == "Threshold"
                       else self._anchor(n).split("#")[0]) in mentioned_docs]
            if focused:
                norms = focused
        for did in sorted(mentioned_docs) if self.enabled("document_focus") else []:
            clauses = [(s, n) for s, n in norms if n.type == "Clause" and n.node_id.startswith(did + "#")]
            duties = [(s, n) for s, n in clauses if not self._penalty_owner(n.node_id)]
            if duties:
                focused_hits.append(duties[0])
            if want_penalty:
                linked = any(n.type == "Obligation" and n.props.get("doc") == did and n.props.get("penalty")
                             for _, n in norms[:8])
                if linked:
                    continue  # 已有精确罚则关系时，不按“罚款”相似度另塞一条处罚。
                penalties = [(s, n) for s, n in clauses if self._penalty_owner(n.node_id)]
                if penalties:
                    focused_hits.append(penalties[0])
        aspect_hits: list[tuple[str, float, Node]] = []
        aspects = self._aspects(question)
        for element, aspect_query in aspects:
            candidates = [(s, n) for s, n in svc._rank(self._expand(aspect_query), day, ["Obligation", "Clause"])
                          if self._aspect_matches(n, element)
                          and (not mentioned_docs or self._anchor(n).split("#")[0] in mentioned_docs)]
            if not re.search(r"验证|核查方式|检查方式", question):
                def verification(n):
                    source = self.store.get_node(self._anchor(n))
                    return re.search(r"通过.+(?:查阅|勘察).+验证", source.props.get("text", "") if source else "")
                candidates = [(s, n) for s, n in candidates if not verification(n)]
            if candidates:
                score, node = candidates[0]
                aspect_hits.append((element, score, node))
                if len(aspects) >= 2:
                    anchor = self._anchor(node)
                    alternatives = [(s, n) for s, n in candidates[1:] if s >= score * .75 and self._anchor(n) != anchor
                                    and self._article_id(self._anchor(n)) != self._article_id(anchor)]
                    other_doc = [(s, n) for s, n in alternatives if self._anchor(n).split("#")[0] != anchor.split("#")[0]]
                    if alternatives:
                        score2, node2 = (other_doc or alternatives)[0]
                        aspect_hits.append((element, score2, node2))

        # 从真实层级关系补齐短小节；点名精确条款或问罚则时不扩范围。
        section_hits = []
        if self.enabled("sections") and not want_penalty and not re.search(r"第[一二三四五六七八九十百\d]+[条款项]|#|\d+\.\d+", question):
            for _, node in norms[:3] + [(s, n) for _, s, n in aspect_hits]:
                section_hits.extend((0.0, n) for n in self._section_complements(self._anchor(node), day))

        # 定义问法只在有名称的定义条款或“本规定所称”条款中选，避免职责条款替代术语。
        if self.enabled("definitions") and re.search(r"定义|术语|叫什么|称为", question):
            definitions = [(s, n) for s, n in norms if n.type == "Clause" and (
                (n.props.get("kind") == "clause" and n.props.get("title") and 0 < len(n.props.get("text", "")) < 200)
                or re.search(r"本(?:规定|法|标准)所称", n.props.get("text", "")))]
            if definitions:
                norms = definitions
            focused_hits = definitions[:3] + focused_hits

        # 时间问题需给出施行、废止的原文出处，而非只有无锚点的元信息。
        version_hits = []
        if self.enabled("temporal") and (parse_date(question) or day != today or re.search(r"生效|施行|废止|新旧|旧规|旧版", question)):
            docs = {f["编号"].removeprefix("DOC.") for f in mentioned} or {self._anchor(n).split("#")[0] for _, n in norms[:2]}
            for n in self.store.nodes("Clause"):
                if n.node_id.split("#")[0] not in docs:
                    continue
                text = n.props.get("text", "")
                if n.props.get("kind") == "cover" or (n.props.get("kind") == "article" and re.search(r"本.{0,8}自.{0,25}起施行", text)):
                    version_hits.append((0.0, n))

        # 表格问题沿既有本体的记录类型映射取原表示例，不让正文义务代替表内内容。
        form_hits = []
        for record in load_schema().get("record_types", []) if self.enabled("forms") else []:
            form = record.get("form")
            name = record["name"]
            if not form or (name not in query and name[-3:] not in query):
                continue
            docs = mentioned_docs or {self._anchor(n).split("#")[0] for _, n in norms[:5]}
            for doc in docs:
                node = self.store.get_node(f"{doc}#{form}")
                if node and valid_on(node.valid_from, node.valid_to, day):
                    form_hits.append((0.0, node))

        cards: list[dict[str, Any]] = []
        shown_pen: set[str] = set()
        texts: list[str] = []
        seen: set[str] = set()
        # 问题里直接点了条款（《××法》第×条第×款）：按日期解析到当时有效的那个版本，放在最前面
        named = []
        try:
            from .assets.citation import resolve
            cites = resolve(question, self.store, day)
        except Exception:        # 解析器只认书名号写法；出错不影响后面的检索
            cites = []
        for c in cites:
            if not c.node_id or c.node_id in seen:
                continue
            seen.add(c.node_id)
            card = self._clause_card(c.node_id, day, None)
            info = svc.cite(c.node_id)
            for k in ("修改后的版本", "修改前的版本"):
                if info.get(k):
                    card[k] = {kk: (_cut(v, 320) if kk == "原文" else v) for kk, v in info[k].items()}
            texts.append(re.sub(r"\s+", "", card["原文"]))
            named.append(card)
            if len(named) >= 3:
                break
        if named:
            out["问题点名的条款（按检索日期解析到当时有效的版本）"] = named
            amendment_docs = set()
            for card in named:
                nodes = [self.store.get_node(card["锚点"])]
                nodes += [self.store.get_node(e.src) for e in self.store.edges(dst=card["锚点"], rel="supersedes")]
                for node in nodes:
                    if node and node.props.get("amended_by"):
                        amendment_docs.add(node.props["amended_by"].split("#")[0])
            amendment_cards = [self._clause_card(n.node_id, day) for n in self.store.nodes("Clause")
                               if n.node_id.split("#")[0] in amendment_docs and re.search(r"本决定自.+施行", n.props.get("text", ""))]
            if amendment_cards and self.enabled("temporal"):
                out["修订决定的施行依据"] = amendment_cards
        thresholds: list[dict[str, Any]] = []
        top = norms[0][0] if norms else 0.0
        cap = 8 if self.semantic else 5
        asks_number = bool(_NUMBER.search(question))
        for s, n in norms:
            if len(cards) >= cap and not asks_number:
                break
            if s < (self.semantic_config["threshold"] if self.semantic else top * 0.35):
                continue
            if n.type != "Threshold" and len(cards) >= cap:
                continue        # 条文卡片已满；问数值的问题继续往后找阈值节点，保证两种单位成对给出
            if n.type == "Threshold":
                if len(thresholds) < 6:
                    name, unit = TABLE_CN.get(n.props.get("table"), (n.props.get("table"), n.props.get("unit") or ""))
                    thresholds.append({"项目": n.props.get("key"), "数值": f"{n.props.get('value')} {unit}".strip(), "含义": name,
                                       "出处": f"《{(self.store.get_asset(n.props.get('doc')) or {}).get('title', n.props.get('doc'))}》附录 C 表 C.1",
                                       "编号": n.node_id, "有效期": self._validity(n, n.props.get("doc") or "", day)})
                continue
            anchor = f"{n.props.get('doc')}#{n.props.get('clause')}" if n.type == "Obligation" else n.node_id
            if anchor in seen:
                continue
            seen.add(anchor)
            card = self._clause_card(anchor, day, n if n.type == "Obligation" else None, with_penalty=True)
            body = re.sub(r"\s+", "", card["原文"])
            if n.type != "Obligation" and any(body and (body in t or (t in body and len(body) < 1.3 * len(t))) for t in texts):
                continue            # 与已列出的条文是同一段话（整条与它唯一的一款，或上下级重复）
            texts.append(body)
            pen = card.get("违反后的罚则")
            if pen:     # 同一条罚则只展开一次；没问处罚时只给第一条
                if pen["锚点"] in shown_pen:
                    card["违反后的罚则"] = f"同上（{pen['出处']}）"
                elif want_penalty or not shown_pen:
                    shown_pen.add(pen["锚点"])
                else:
                    card["违反后的罚则"] = {"出处": pen["出处"], "锚点": pen["锚点"]}
            cards.append(card | {"相关度": round(s, 1)})
        # 保留原检索的五张卡，各方面另保留一条，最多十一张；不挤掉原有依据。
        aspect_anchors: set[str] = set()
        aspect_rows = []
        for element, score, node in aspect_hits:
            anchor = self._anchor(node)
            aspect_anchors.add(anchor)
            aspect_rows.append({"方面": element, "最相关依据": anchor})
            if anchor not in seen:
                cards.append(self._clause_card(anchor, day, node if node.type == "Obligation" else None) | {"相关度": round(score, 1)})
                seen.add(anchor)
        for score, node in focused_hits[:3] + version_hits[:2] + section_hits + form_hits[:1]:
            anchor = self._anchor(node)
            aspect_anchors.add(anchor)
            if anchor not in seen:
                cards.append(self._clause_card(anchor, day) | {"相关度": round(score, 1)})
                seen.add(anchor)
        if aspect_rows:
            out["分别检索的方面"] = aspect_rows
        # 问题点了具体气体时只留这几种（“一氧化碳”的检索会连带命中“二氧化碳”）
        asked_gases = {t["项目"] for t in thresholds if t["项目"] and t["项目"] in question}
        if asked_gases:
            thresholds = [t for t in thresholds if t["项目"] in asked_gases]
        # 同一气体的两张表（mg/m³ 与 ppm）成对给出，避免模型自己换算
        if thresholds:
            keys = {t["项目"] for t in thresholds}
            have = {t["编号"] for t in thresholds}
            for t in self.store.nodes("Threshold"):
                if t.props.get("key") in keys and t.node_id not in have and valid_on(t.valid_from, t.valid_to, day) and len(thresholds) < 8:
                    name, unit = TABLE_CN.get(t.props.get("table"), (t.props.get("table"), ""))
                    thresholds.append({"项目": t.props.get("key"), "数值": f"{t.props.get('value')} {unit}".strip(), "含义": name,
                                       "出处": f"《{(self.store.get_asset(t.props.get('doc')) or {}).get('title', t.props.get('doc'))}》附录 C 表 C.1",
                                       "编号": t.node_id, "有效期": self._validity(t, t.props.get("doc") or "", day)})
            thresholds.sort(key=lambda t: (t["项目"], t["含义"]))
            # 同一种气体的两种单位写成一句，避免模型把 ppm 和 mg/m³ 当成同一个数
            merged: dict[str, dict[str, Any]] = {}
            for t in thresholds:
                m = merged.setdefault(t["项目"], {"项目": t["项目"], "含义": "有毒有害气体报警值", "数值": [], "出处": t["出处"], "有效期": t["有效期"], "编号": []})
                m["数值"].append(t["数值"])
                m["编号"].append(t["编号"])
                node_obj = self.store.get_node(t["编号"])
                if node_obj and isinstance(node_obj.props.get("enterprise_value"), (int, float)) and node_obj.props["enterprise_value"] < node_obj.props.get("value", 0):
                    _, u = TABLE_CN.get(node_obj.props.get("table"), ("", ""))
                    m["企业内部报警设定值"] = f"{node_obj.props['enterprise_value']} {u}".strip() + "（仅用于设备报警设定，不改变法定进入限值）"
            thresholds = []
            for m in merged.values():
                mg = next((v for v in m["数值"] if "mg" in v), None)
                ppm = next((v for v in m["数值"] if "ppm" in v), None)
                m["数值"] = f"{mg}，换算成体积比是 {ppm}（两个数是同一个限值的两种单位，不能互换单位）" if mg and ppm else "、".join(m["数值"])
                thresholds.append(m)
        out["规定"] = cards
        related = [] if self.semantic else self._same_element(norms, seen, day)
        if related:
            out["同一管理环节的其他要求（需要引用时写锚点；要原文可用 cite）"] = related
        if thresholds:
            out["数值界限"] = thresholds
            out["数值界限说明"] = "报警值是检测报警仪的设定值；能否进入要看“进入条件”那一条规定，两者不要混用。"

        files = mentioned
        if len(files) > 3:      # 版本多的文件（如安全生产法）只留当天有效的那一版和它前后各一版
            idx = next((i for i, f in enumerate(files) if any(k.endswith("是否有效") and v == "有效" for k, v in f.items())), len(files) - 1)
            fam = [f for f in files if f["名称"][:8] == files[idx]["名称"][:8]]
            if len(fam) == len(files):
                files = files[max(0, idx - 1): idx + 2]
        if files:
            out["涉及的文件"] = files

        # 其他时期的规定：问题在比较新旧、或点名的文件当天不在有效期内时才给
        stale_doc = any(v in ("已失效", "尚未施行") for f in files for k, v in f.items() if k.endswith("是否有效"))
        if _TEMPORAL.search(question) or stale_doc or day != today:
            other = []
            seen_o: set[str] = set(seen)
            kin = self._related_docs({c["锚点"].split("#")[0] for c in cards + named} | {f["编号"].removeprefix("DOC.") for f in files})
            for s, n in svc._rank(question, None, None):
                if s < top * 0.6:
                    break
                if n.type not in ("Obligation", "Clause") or valid_on(n.valid_from, n.valid_to, day):
                    continue
                anchor = f"{n.props.get('doc')}#{n.props.get('clause')}" if n.type == "Obligation" else n.node_id
                if anchor in seen_o or anchor.split("#")[0] not in kin:
                    continue        # 只留同一部规定的其他版本，或与它有替代关系的规定
                seen_o.add(anchor)
                c = self._clause_card(anchor, day, n if n.type == "Obligation" else None)
                other.append({k: c[k] for k in ("出处", "锚点", "有效期", "原文") if k in c})
                if len(other) >= 3:
                    break
            if other:
                out[f"{day} 当天不适用的相近规定（只用于新旧对比，不能当作当天的依据）"] = other

        # 案例
        intent = case_intent(question) if self.enabled("cases") else None
        want_case = bool(_CASE.search(question)) or bool(intent)
        cases = []
        if self.semantic and self.semantic_config.get("cases") and want_case:
            from .pack_semantic import semantic_cases
            try:
                cases = semantic_cases(self, question)
            except Exception:
                cases = []
        if intent and not cases:
            cached = getattr(svc, "_pack_case_evidence", None)
            if cached is None or cached[0] != self.store.current_version():
                cached = (self.store.current_version(), CaseEvidence(self.store))
                svc._pack_case_evidence = cached
            for n in cached[1].rank(question, intent, limit=2):
                card = self._case_card(n)
                if n.type == "PenaltyCase":
                    card["事实"] = excerpt(n.props.get("facts", ""), question, 850)
                    card["处罚"] = excerpt(n.props.get("penalty", ""), question, 1100)
                else:
                    card["事实与原因原文"] = cached[1].passages_for(n.node_id, question, expand_aliases=self.enabled("aliases"))
                    card["受伤人数"] = n.props.get("injured")
                cases.append(card)
        elif want_case and not cases:
            for s, n in svc._rank(question, None, list(CASE_TYPES)):
                cases.append(self._case_card(n))
                if len(cases) >= 3:
                    break
        elif not want_case:       # 没问案例：只给一个因违反命中条款而被处罚的案例（沿图谱里的“违反”关系找，不靠文字相似）
            arts = {self._article_id(c["锚点"]) for c in cards[:3]}
            case_rank = {n.node_id: i for i, (_, n) in enumerate(x for x in ranked if x[1].type == "PenaltyCase")}
            linked = [n for n in self.store.nodes("PenaltyCase")
                      if any(self._article_id(e.dst) in arts for e in self.store.edges(src=n.node_id, rel="violates"))]
            linked.sort(key=lambda n: (case_rank.get(n.node_id, 10 ** 6), n.node_id))
            cases = [self._case_card(n) for n in linked[:1]]
        if cases:
            out["相关案例"] = cases
        if intent and not re.search(r"法条|哪条|哪些条|义务|法规要求|法律要求", question):
            # 纯案例问题由事实、原因、后果及案例自身引用的依据作答，避免一般法条压过事故事实。
            cards.clear()
            named.clear()
            for key in list(out):
                if key.startswith("同一管理环节") or key in ("数值界限", "数值界限说明", "分别检索的方面"):
                    out.pop(key)

        # 适用范围：命中文件有行业限制时提醒
        scope, warn = [], []
        docs_hit = {c["锚点"].split("#")[0] for c in cards} | {f["编号"].removeprefix("DOC.") for f in files}
        asked = set(_INDUSTRY.findall(industry_text(question) + " " + (industry or "")))
        for d in self.store.nodes("Document"):
            did = d.node_id.removeprefix("DOC.")
            inc, exc = d.props.get("scope_industries") or [], d.props.get("scope_excluded") or []
            if did not in docs_hit or not (inc or exc) or not valid_on(d.valid_from, d.valid_to, day):
                continue
            line = f"《{d.label}》"
            if inc:
                line += "只适用于：" + "、".join(inc)
            if exc:
                line += ("；" if inc else "") + "不适用于：" + "、".join(scope_text(exc))
            clause = self._scope_clause(did)
            if clause:
                line += f"（依据：{self._source(clause)}，锚点 {clause}）"
            scope.append(line)
            out_of = sorted(w for w in asked if any(w in x or x in w for x in exc) or (inc and w in _NOT_GONGMAO))
            # 危险化学品只排除生产企业和带储存的经营企业，提示里写明条件，不能说成凡涉及危化品都不适用
            hazchem = sorted(w for w in asked if w in ("危险化学品", "危化品")) if "危险化学品生产经营" in exc and not inc else []
            if hazchem:
                warn.append(f"问题涉及“{'、'.join(hazchem)}”：如果是危险化学品生产企业或带储存的经营企业，不在《{d.label}》的适用范围内，"
                            "不能用它来回答这部分；不带储存的经营企业不属于这一排除。")
                out_of = [w for w in out_of if w not in hazchem]
            if out_of:
                warn.append(f"问题涉及“{'、'.join(out_of)}”，不在《{d.label}》的适用范围内，不能用它来回答这部分。")
        if scope:
            out["适用范围"] = scope
        if warn:
            out["范围提示"] = warn + ["知识库只收了有限空间作业（工贸企业为主）的规定；超出范围的问题请如实说明“现有资料无法回答”。"]
        if industry:
            out["所问行业"] = industry

        if not cards and not thresholds and not cases:
            out["没有找到"] = "知识库里没有找到与这个问题相关的规定。请如实告诉用户没有找到，不要凭记忆作答。"
        if warn and not re.search(r"适用|范围|行业|直接套", question) and not cases:
            out["没有找到"] = "知识库里没有找到所问行业可适用的专门规定，不能直接套用工贸规定。"
        if _INSTANCE.search(question) and re.search(r"我们|我厂|本厂|这次|本次|具体", question):
            out["没有找到"] = "知识库只有规范及历史案例，没有本次个案材料，不能推定具体金额或日程。"
        if self.semantic:
            out["相关但未展开的条款编号"] = [self._anchor(n) for s, n in norms
                if self._anchor(n) not in seen and s >= self.semantic_config["threshold"]][:12]
        checklist = self._checklist(out, question, day, norms, named, aspect_anchors, industry)

        out["下一步"] = svc.next_step("请直接作答：照“作答要点”的“必须写”逐条写全，不要漏；“可以补充”按需要选；清单之外的内容不要写。"
                                   "数值、比较词和处罚条件照原文；缺少证据不能说成没有做到。")
        # 清单置前。重复原文仍保留给现有调用者；超预算先移除补充句子，不截断 JSON 或罚则档。
        source = {"问题": out.pop("问题"), "作答要点": checklist, **out}
        base_budget = min(budget, 8500)
        result = self._finalize_budget(source, base_budget, bool(queries) or budget != 8500)
        if not queries and budget == 8500:
            return result
        size = len(json.dumps(result, ensure_ascii=False))
        if size > base_budget:
            return {}  # 连清单外壳也放不下。
        if "作答要点" not in result:
            return result
        occupied = self._pack_anchors(result)
        checklist = result["作答要点"]

        def fitting_lines(anchors, key, remaining):
            lines = []
            for anchor in anchors:
                if remaining < len(anchor) + 4:
                    continue
                line = self._sentence(anchor)
                if line in checklist["必须写"] or line in checklist["可以补充"] or line in lines:
                    continue
                extra = len(json.dumps(line, ensure_ascii=False)) + (2 if checklist[key] or lines else 0)
                if extra <= remaining:
                    lines.append(line)
                    remaining -= extra
            return lines, remaining

        # 宽包只使用新增字符。候选顺序取自原包，规划不会挤掉同预算原本能带出的依据。
        wide_lines = []
        if budget > 8500:
            ranked_anchors = [self._anchor(n) for _, n in norms if n.type in ("Obligation", "Clause")]
            selected = [a for a in dict.fromkeys(ranked_anchors) if a in occupied]
            selected.extend(sorted(occupied.difference(selected)))
            neighbors = [n.node_id for a in selected for n in self._structural_neighbors(a, day)]
            wide = [a for a in dict.fromkeys(neighbors + ranked_anchors) if a not in occupied]
            # 基包可以补充为空时，为两个分别计量的数组段之间预留分隔符。
            extra = budget - base_budget - (0 if checklist["可以补充"] else 2)
            wide_lines, _ = fitting_lines(wide, "可以补充", extra)

        primary = []
        secondary = []
        used = occupied.copy()
        ranked_queries = []
        for planned in queries or []:
            ranked = svc._rank(self._expand(planned), day, None)
            if self.semantic:
                from .pack_semantic import rerank_norms
                try:
                    ranked = rerank_norms(self, planned, ranked, self.semantic_config)
                except Exception:
                    pass  # 沿用已按日期过滤的融合排名。
            anchors = dict.fromkeys(self._anchor(n) for _, n in ranked if n.type == "Obligation" or
                                    (n.type == "Clause" and n.props.get("text") and
                                     n.props.get("kind") not in ("cover", "chapter", "section", "preamble")))
            first = next((a for a in anchors if a not in used), None)
            if first:
                primary.append(first)
                used.add(first)
            ranked_queries.append(anchors)
        for anchors in ranked_queries:
            top = [a for a in anchors if a not in used][:3]
            secondary.extend(top)
            used.update(top)
        required, free = fitting_lines(primary, "必须写", base_budget - size)
        checklist["必须写"].extend(required)
        optional, _ = fitting_lines(secondary, "可以补充", free)
        checklist["可以补充"].extend(optional)
        seen_lines = set(checklist["必须写"] + checklist["可以补充"])
        checklist["可以补充"].extend(line for line in wide_lines if line not in seen_lines)
        return result

    def _same_element(self, norms: list[tuple[float, Node]], seen: set[str], day: str, elements: int = 2,
                      limit: int = 12) -> list[dict[str, Any]]:
        """沿图谱扩一步：命中的义务属于哪些管理环节，就把这些环节里当天有效的其他义务也列出来。
        口语问题常常只撞上一条，而完整的回答要用到同一环节里相邻的几条（如监护人的职责分在三四条里）。"""
        els: list[str] = []
        for _, n in norms[:6]:
            e = n.props.get("element") if n.type == "Obligation" else None
            if e and e not in els:
                els.append(e)
        els = els[:elements]
        if not els:
            return []
        rank = {n.node_id: i for i, (_, n) in enumerate(norms)}
        rows = []
        for o in self.store.nodes("Obligation"):
            if o.status == "rejected" or o.props.get("element") not in els or not valid_on(o.valid_from, o.valid_to, day):
                continue
            anchor = f"{o.props.get('doc')}#{o.props.get('clause')}"
            if anchor in seen:
                continue
            rows.append((els.index(o.props["element"]), rank.get(o.node_id, 10 ** 6), anchor, o))
        rows.sort(key=lambda r: (r[1], r[0], r[2]))
        out, used = [], set()
        for _, _, anchor, o in rows:
            if anchor in used:
                continue
            used.add(anchor)
            out.append({"环节": o.props["element"], "要求": o.props.get("summary"), "锚点": anchor})
            if len(out) >= limit:
                break
        return out

    def _case_card(self, n: Node) -> dict[str, Any]:
        p = n.props
        if n.type == "PenaltyCase":
            basis = [self._source(e.dst) for e in self.store.edges(src=n.node_id, rel="violates")][:2]
            return {"编号": n.node_id, "类别": "行政处罚案例", "标题": n.label, "日期": p.get("date"), "地区": p.get("region"),
                    "事实": _cut(p.get("facts"), 170, "…"), "处罚": _cut(p.get("penalty"), 200, "…"), "违反的条款": basis}
        finds = []
        for e in self.store.edges(src=n.node_id, rel="has_finding")[:40]:
            f = self.store.get_node(e.dst)
            if f is not None and f.props.get("evidence"):
                finds.append({"环节": "、".join(list(f.props["evidence"])[:3]), "认定": _cut(f.props.get("text") or f.label, 110, "…")})
            if len(finds) >= 3:
                break
        return {"编号": n.node_id, "类别": "事故调查报告", "标题": n.label, "日期": p.get("date"), "地区": p.get("region"),
                "空间类型": p.get("space_type"), "死亡人数": p.get("deaths"),
                "调查认定的问题（候选，机器从报告里摘出，未逐条人工确认）": finds}
