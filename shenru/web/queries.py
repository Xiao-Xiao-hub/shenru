"""查看端补充的只读查询；业务操作仍通过 Service 完成。

这里只做两件事：把几处数据拼到一起，以及把内部编号换成读者看得懂的名称（词表在 labels.py）。
结论、统计口径都直接取自核查与认定的结果，不在这里重新判断。
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import asdict
from typing import Any

from ..api import SEVERITY_CN, STATUS_CN, Service
from ..reason.check import BLOCKING_FAIL, BLOCKING_OPEN, applicable_docs, decide, prepare_facts, tables_on
from ..store import Edge, Node
from . import labels as L

GROUPS = ["否决项问题", "整改项问题", "需现场确认", "已满足", "不适用"]
INTERNAL = ("rev", "added_in", "removed_in")
OBLIGATION_ORDER = ["subject", "phase", "element", "modality", "severity", "verify", "kind", "doc", "clause",
                    "penalty", "applies_when", "check", "claim"]
STD_DOCS = {"GB": "GB46768-2025", "13": "MEM13-2023"}


def differences(before: dict, after: dict, prefix: str = "") -> list[dict]:
    """逐项比较属性，不把未改动的属性混入差异。"""
    rows = []
    for key in sorted(before.keys() | after.keys()):
        a, b = before.get(key), after.get(key)
        name = f"{prefix}{key}"
        if isinstance(a, dict) and isinstance(b, dict):
            rows.extend(differences(a, b, name + "."))
        elif a != b:
            rows.append({"属性": name, "之前": a, "之后": b})
    return rows


def group_of(status: str, severity: str) -> str:
    """一条义务结论归到报告的哪一组。"""
    fixed = {"satisfied": "已满足", "not_applicable": "不适用", "needs_onsite": "需现场确认"}.get(status)
    return fixed or ("否决项问题" if severity == "blocking" else "整改项问题")


class Queries:
    def __init__(self, service: Service) -> None:
        self.api = service
        self.store = service.store

    # ------------------------------------------------------------ 名称
    def title(self, node_id: str, version: int | None = None) -> str:
        """一个图谱节点给人看的名称；找不到就原样返回编号。"""
        n = self.store.get_node(node_id, version) or self.store.get_node(node_id)
        return self.node_title(n) if n else node_id

    @staticmethod
    def node_title(n: Node) -> str:
        if n.type == "Threshold":
            return f"{n.props.get('key')} · {L.cn(n.props.get('table'))}"
        return n.label or n.node_id

    def short_title(self, n: Node) -> str:
        """关系图里用的短名称：条款只写文件简称和条款号。"""
        if n.type == "Clause" and "#" in n.node_id:
            return self.clause_no(n.node_id)
        return (n.props.get("short") if n.type == "Document" else None) or self.node_title(n)

    def clause_no(self, anchor_id: str) -> str:
        """条款的简短写法：文件简称 + 条款号，如“GB 46768 5.9.1 c)”“13 号令 第七条”。"""
        doc_id = anchor_id.split("#", 1)[0]
        doc = self.store.get_node("DOC." + doc_id)
        anchor = self.store.get_anchor(anchor_id) or {}
        no = (anchor.get("locator") or {}).get("label") or anchor_id.partition("#")[2]
        short = (doc.props.get("short") or doc.label) if doc else doc_id
        return f"{short} {no}"

    def document(self, doc_id: str) -> dict:
        n = self.store.get_node("DOC." + doc_id)
        return {"编号": doc_id, "节点": "DOC." + doc_id if n else None, "名称": n.label if n else doc_id,
                "文号": n.props.get("doc_no") if n else None, "类别": n.props.get("kind") if n else None,
                "有效期": f"{n.valid_from or '…'} 至 {n.valid_to or '今'}" if n else None}

    def readable(self, text: str) -> str:
        """把一句说明里出现的节点编号换成名称（如重算原因、案例对齐说明）。"""
        def swap(m: re.Match) -> str:
            token = m.group(0)
            n = self.store.get_node(token) or self.store.get_node("DOC." + token)
            return f"「{self.node_title(n)}」" if n else token
        return re.sub(r"[A-Za-z][\w.\-#]*", swap, text)

    # ------------------------------------------------------------ 作业
    @staticmethod
    def _saved_verdict(decision: dict | None, current: list[dict], date: str | None) -> tuple[str, str]:
        if not decision:
            return "尚未核查", ""
        detail = decision["detail"]
        if decision["status"] == "可作业" and "note" not in detail:
            rows = [c["detail"] for c in current if c["subject"] != "DECISION"]
            if not date or decide(rows) == "无法判断":
                return "无法判断", "旧核查记录缺少作业日期或可判定的适用义务，请重新核查。"
        return decision["status"], detail.get("note", "")

    def jobs(self) -> list[dict]:
        rows = []
        for j in self.store.jobs():
            current = self.store.conclusions(j["job_id"])
            decision = next((c for c in current if c["subject"] == "DECISION"), None)
            counts = Counter(group_of(c["status"], c["detail"]["severity"]) for c in current if c["subject"] != "DECISION")
            date = self.api._fact_value(j["facts"], "job.date")
            rows.append({"编号": j["job_id"], "标题": j["title"],
                         "日期": date,
                         "结论": self._saved_verdict(decision, current, date)[0],
                         "分组": {g: counts.get(g, 0) for g in GROUPS}, "条数": sum(counts.values())})
        return rows

    def report(self, job_id: str) -> dict | None:
        j = self.store.get_job(job_id)
        if j is None:
            return None
        current = self.store.conclusions(job_id)
        decision = next((c for c in current if c["subject"] == "DECISION"), None)
        version = decision["kg_version"] if decision else self.store.current_version()
        date = self.api._fact_value(j["facts"], "job.date")
        ctx = j["facts"].get("job", {})
        docs = applicable_docs(self.store, {k: self.api._fact_value(ctx, k) for k in ctx}, date, version)
        tables, _ = tables_on(self.store, date, version)
        facts = prepare_facts(j["facts"], [r for p in docs.values() for r in p.get("derive", [])], tables)
        groups: dict[str, list] = {k: [] for k in GROUPS}
        blocking = Counter()
        for c in current:
            if c["subject"] == "DECISION":
                continue
            f = self.api.explain(job_id, c["subject"])
            ob = self.api.kg_node(c["subject"], c["kg_version"])
            f["责任主体"] = ob.get("属性", {}).get("subject", "未登记")
            f["阶段"] = ob.get("属性", {}).get("phase", "未登记")
            f["引文"] = self.citation(f["条款"]["锚点"])
            f["条款号"] = self.clause_no(f["条款"]["锚点"])
            f["结果说明"] = L.STATUS_NOTES.get(f["结果"], "")
            used = c["detail"].get("used", [])
            leaves = [p for p in used if not any(x.startswith(p + ".") or x.startswith(p + "[") for x in used if x != p)]
            f["核对到的事实"] = {p: self.api._fact_value(facts, p) for p in leaves}
            f["事实"] = L.fact_view(f["核对到的事实"])
            f["缺少"] = self._missing(f.get("缺少的材料或字段", []), j["facts"])
            f["材料引文"] = [self.citation(a) for a in c["detail"].get("anchors", [])]
            f["阈值"] = [self._threshold(t["编号"], c["kg_version"]) for t in f.get("用到的阈值", [])]
            used_thresholds = {item["编号"] for item in f["阈值"]}
            f["规则引用"] = []
            for link in f.get("义务引用", []):
                if link["编号"] in used_thresholds:
                    continue
                target = self.store.get_node(link["编号"], c["kg_version"])
                if target:
                    f["规则引用"].append(link | {"名称": self.node_title(target)})
            for s in f.get("相似事故", []):
                s["引文"] = self.citation(s["出处"]) if s.get("出处") else None
            groups[group_of(c["status"], c["detail"]["severity"])].append(f)
            if c["detail"]["severity"] == "blocking":
                blocking["fail" if c["status"] in BLOCKING_FAIL else "open" if c["status"] in BLOCKING_OPEN else "ok"] += 1
        for rows in groups.values():
            rows.sort(key=lambda f: (list(SEVERITY_CN.values()).index(f["等级"]), f["义务"]))
        history: dict[str, list] = defaultdict(list)
        for c in sorted(self.store.conclusions(job_id, current_only=False), key=lambda x: x["created_at"]):
            history[c["subject"]].append({"版本": c["kg_version"], "结果": STATUS_CN.get(c["status"], c["status"]),
                                          "已替代": c["superseded_by"] is not None})
        verdict, note = self._saved_verdict(decision, current, date)
        return {"标题": j["title"], "编号": job_id, "日期": date, "版本": version,
                "解析告警": j["facts"].get("_issues", []),
                "结论": verdict, "结论说明": self._verdict_note(verdict, blocking, groups) + note,
                "依据文件": [self.document(d) for d in docs], "分组": groups, "分组说明": L.GROUP_NOTES,
                "条数": sum(len(v) for v in groups.values()),
                "统计": dict(Counter(STATUS_CN.get(c["status"], c["status"]) for c in current if c["subject"] != "DECISION")),
                "历史": [{"对象": k, "名称": "作业总体结论" if k == "DECISION" else self.title(k), "记录": v}
                       for k, v in history.items() if len({r["版本"] for r in v}) > 1]}

    @staticmethod
    def _verdict_note(verdict: str, blocking: Counter, groups: dict[str, list]) -> str:
        """用一句话说明结论是怎么来的；数字取自同一批结论，判定规则与核查引擎的 decide 一致。"""
        fail, open_ = blocking["fail"], blocking["open"]
        if verdict == "不得作业" and fail:
            more = f"，另有 {open_} 项否决项缺少证据" if open_ else ""
            return f"{fail} 项否决项的材料表明没有做到{more}。整改并重新核查前不得作业。"
        if verdict == "需补证" and open_ and not fail:
            return f"没有发现否决项不满足，但有 {open_} 项否决项缺少证据。补齐材料后重新核查。"
        if verdict == "可作业" and not fail and not open_:
            major, onsite = len(groups["整改项问题"]), len(groups["需现场确认"])
            rest = [f"{major} 项整改项问题应当整改" if major else "", f"{onsite} 项要求需要到现场确认" if onsite else ""]
            rest = "，".join(x for x in rest if x)
            return "能凭材料核对的适用否决项全部满足。" + (f"另有 {rest}。" if rest else "")
        return L.VERDICT_NOTES.get(verdict, "")

    @staticmethod
    def _missing(paths: list[str], facts: dict) -> list[dict]:
        """缺少的字段按材料归拢；整份材料都没有提供的单独标出。"""
        by: dict[str, dict] = {}
        for p in paths:
            f = L.field(p)
            section = p.split(".", 1)[0]
            row = by.setdefault(section, {"材料": f["材料"], "整份缺失": not facts.get(section), "字段": []})
            row["字段"].append(f)
        return list(by.values())

    def _threshold(self, node_id: str, version: int | None) -> dict:
        n = self.store.get_node(node_id, version)
        if n is None:
            return {"编号": node_id, "名称": node_id, "值": None, "单位": "", "表": ""}
        table = n.props.get("table")
        return {"编号": node_id, "名称": n.props.get("key") or n.label, "值": n.props.get("value"),
                "单位": L.THRESHOLD_UNITS.get(table, ""), "表": L.cn(table)}

    def citation(self, anchor_id: str) -> dict:
        a = self.store.get_anchor(anchor_id)
        out = self.api.cite(anchor_id) | {"资料编号": a["asset_id"] if a else None, "锚点": anchor_id}
        spot = L.anchor_spot(anchor_id)
        if spot and a:
            out |= {"材料": spot["材料"], "位置": spot["位置"]}
            lead = spot["位置"] + "："
            if a["text"].startswith(lead):       # 表单字段的原文就是“位置：取值”，页面上不必把位置说两遍
                out["取值"] = a["text"][len(lead):]
        return out

    # ------------------------------------------------------------ 资料
    def assets(self) -> list[dict]:
        return [self.store.get_asset(r[0]) for r in self.store.db.execute("SELECT asset_id FROM assets ORDER BY kind, asset_id")]

    def asset(self, asset_id: str) -> dict | None:
        a = self.store.get_asset(asset_id)
        if not a:
            return None
        anchors = self.store.anchors_of(asset_id)
        for x in anchors:
            spot = L.anchor_spot(x["anchor_id"])
            label = x["locator"].get("label") or ""
            x["位置"] = spot["位置"] if spot else " ".join(str(v) for v in (label, x["locator"].get("title")) if v)
        return a | {"锚点": anchors}

    def library(self, stats: dict) -> list[dict]:
        """首页“库里有什么”：按本体的三层列出各类节点的数量。"""
        layers = [("规范", "法规和标准规定了什么", ["Document", "Clause", "Obligation", "Threshold", "Term"]),
                  ("案例", "现实里发生过什么", ["Incident", "Finding", "PenaltyCase", "ViolationPattern", "Lesson"]),
                  ("概念", "把规范和案例对到一起的词表", ["ControlElement", "Role", "SpaceType", "Hazard", "Gas", "Activity",
                                              "RecordType", "Industry"])]
        nodes = stats["节点"]
        out = [{"层": name, "说明": note, "类": [{"类型": t, "数量": nodes[t]} for t in types if nodes.get(t)]}
               for name, note, types in layers]
        known = {t for _, _, types in layers for t in types}
        other = [{"类型": t, "数量": c} for t, c in nodes.items() if t not in known]
        if other:
            out.append({"层": "其他", "说明": "", "类": other})
        return [layer for layer in out if layer["类"]]

    # ------------------------------------------------------------ 知识变更
    def changes(self) -> list[dict]:
        return [self.change(r[0]) for r in self.store.db.execute("SELECT change_set_id FROM change_sets ORDER BY created_at DESC")]

    def change(self, cs_id: str) -> dict | None:
        cs = self.store.get_change_set(cs_id)
        if not cs:
            return None
        version = cs["review"].get("version", self.store.current_version() + 1) - 1
        ops = []
        for op in cs["ops"]:
            is_edge = "edge" in op["op"]
            field = "edge" if is_edge else "node"
            key = f"{field}_id"
            new = op.get(field, {})
            identifier = op.get(key) or new.get(key)
            if is_edge and not identifier:
                identifier = f"{new['src']}|{new['rel']}|{new['dst']}"
            old_obj = (self.store.get_edge if is_edge else self.store.get_node)(identifier, version)
            old = asdict(old_obj) if old_obj else {}
            old = {k: v for k, v in old.items() if k not in INTERNAL}
            if op["op"] == "set_validity":
                new = old | {k: op[k] for k in ("valid_from", "valid_to") if k in op}
            elif op["op"].startswith("upsert"):
                new = asdict((Edge if is_edge else Node)(**new))
                new = {k: v for k, v in new.items() if k not in INTERNAL}
            shape = new or old
            if is_edge:
                name = f"{self.title(shape.get('src', ''))} —{L.cn(shape.get('rel', ''))}→ {self.title(shape.get('dst', ''))}"
                kind = "关系"
            else:
                name = self.node_title(Node(identifier, shape.get("type", ""), shape.get("label", ""), shape.get("props") or {}))
                kind = L.cn(shape.get("type", "")) or "节点"
            action = ("移除" if op["op"].startswith("remove") else "修改有效期" if op["op"] == "set_validity"
                      else "修改" if old else "新增")
            ops.append({"编号": identifier, "关系": is_edge, "操作": op["op"], "动作": action, "名称": name, "类型": kind,
                        "节点类型": shape.get("type"), "差异": self.readable_delta(differences(old, new)),
                        "新增": not old})
        return cs | {"操作": ops}

    def preview_view(self, preview: dict) -> list[dict]:
        """影响预览按作业归拢：每个作业的总体结论变化，以及逐条要重算的要求、原因和结果变化。"""
        changes = {(c["作业"], c["对象"]): c for c in preview.get("结论将变化", [])}
        jobs: dict[str, dict] = {}

        def job(job_id: str) -> dict:
            if job_id not in jobs:
                j = self.store.get_job(job_id)
                jobs[job_id] = {"作业": job_id, "标题": j["title"] if j else job_id,
                                "总体": changes.get((job_id, "DECISION")), "条目": [], "变化数": 0}
            return jobs[job_id]

        listed = set()
        for r in preview.get("将要重算", []):
            change = changes.get((r["作业"], r["义务"]))
            listed.add((r["作业"], r["义务"]))
            row = job(r["作业"])
            row["条目"].append({"义务": r["义务"], "要求": self.title(r["义务"]), "原因": self.readable(r["原因"]), "变化": change})
            row["变化数"] += bool(change)
        for (job_id, subject), change in changes.items():       # 结论会变、但不在重算清单里的（如被移除的义务）
            if subject != "DECISION" and (job_id, subject) not in listed:
                row = job(job_id)
                row["条目"].append({"义务": subject, "要求": self.title(subject), "原因": "", "变化": change})
                row["变化数"] += 1
        for row in jobs.values():
            row["条目"].sort(key=lambda r: (r["变化"] is None, r["义务"]))
        return list(jobs.values())

    def unaffected(self, preview: dict) -> int:
        """新增义务没有旧结论，不应从已有结论总数中扣减。"""
        affected = {(r["作业"], r["义务"]) for r in preview.get("将要重算", [])}
        return sum(c["subject"] != "DECISION" and (c["job_id"], c["subject"]) not in affected
                   for c in self.store.conclusions())

    # ------------------------------------------------------------ 节点
    def revisions(self, node_id: str) -> list[dict]:
        """按图谱版本列出节点内容的变化；同一版本内的多次写入（构建过程的中间步骤）只看最后一次。"""
        per_version: dict[int, dict] = {}
        for row in self.store.db.execute("SELECT * FROM nodes WHERE node_id = ? ORDER BY rev", [node_id]):
            new = dict(row)
            new["props"] = json.loads(new["props"])
            per_version[new["added_in"]] = new
        out, old = [], {}
        for version in sorted(per_version):
            new = per_version[version]
            content = {k: v for k, v in new.items() if k not in INTERNAL}
            out.append(new | {"差异": self.readable_delta(differences(old, content)), "首次": not old})
            old = content
        return out

    @staticmethod
    def readable_delta(rows: list[dict]) -> list[dict]:
        """差异表里的表达式和字段路径也换成中文读法。"""
        def read(key: str, v: Any) -> Any:
            if v is None:
                return v
            if key in ("applies_when", "check", "when"):
                return L.read_expr(v) or v
            if key in ("claim", "set"):
                return L.field_text(v)
            if key == "derive" and isinstance(v, list):
                return "；".join(f"当 {L.read_expr(r.get('when')) or r.get('when')} 时，推出 {L.field_text(r.get('set', ''))}"
                                for r in v) or None
            return v
        for r in rows:
            key = r["属性"].rsplit(".", 1)[-1]
            r["之前"], r["之后"] = read(key, r["之前"]), read(key, r["之后"])
        return rows

    def props_view(self, node: dict, quoted: set[str] = frozenset()) -> list[dict]:
        """节点属性的呈现：键换成中文；表达式给出中文读法；指向别的节点的给出名称和链接。quoted 是已在出处里展示过的原文。"""
        kind, props = node["类型"], dict(node.get("属性") or {})
        keys = [k for k in OBLIGATION_ORDER if k in props] + [k for k in props if k not in OBLIGATION_ORDER] \
            if kind == "Obligation" else list(props)
        doc = props.get("doc") or node["编号"].split("#", 1)[0].removeprefix("DOC.")
        rows = []
        for key in keys:
            value = props[key]
            row: dict[str, Any] = {"键": L.key_cn(key, kind), "原键": key, "类型": "值", "值": value}
            if kind == "Obligation" and key == "check" and not value:
                row |= {"类型": "文字", "值": "没有可以用材料核对的规则，核查时列为“需现场确认”。"}
            elif kind == "Obligation" and key == "applies_when" and not value:
                row |= {"类型": "文字", "值": "没有附加条件：对适用文件范围内的作业都适用。"}
            elif value is None or value == "" or value == [] or value == {}:
                continue
            elif key == "summary" and value == node.get("名称"):
                continue
            elif kind == "Clause" and (key == "no" or (key == "text" and value in quoted)):
                continue
            elif key in ("applies_when", "check"):
                row |= {"类型": "规则", "读法": L.read_expr(value), "值": value}
            elif key == "claim":
                row |= {"类型": "文字", "值": L.field_text(value), "提示": value}
            elif key in {"unmapped_record_fields", "fact_paths"}:
                row |= {"类型": "文字", "值": "、".join(L.field_text(path) for path in value)}
            elif key == "fact_section":
                row |= {"类型": "文字", "值": L.SECTIONS.get(value, value)}
            elif key == "doc":
                row |= {"类型": "链接", "值": [self._link("DOC." + value)]}
            elif key in ("clause", "penalty"):
                row |= {"类型": "链接", "值": [self._link(f"{doc}#{value}")]}
            elif key == "std":
                row |= {"类型": "链接", "值": self._std(value)}
            elif key == "derive":
                row |= {"类型": "推导", "值": [{"推出": L.field_text(r["set"]), "条件": L.read_expr(r["when"]) or r["when"],
                                             "原式": r["when"],
                                             "依据": self._link(r.get("basis_anchor") or f"{doc}#{r['basis']}")
                                             if r.get("basis_anchor") or r.get("basis") else None}
                                            for r in value]}
            elif key == "value" and kind == "Threshold":
                unit = L.THRESHOLD_UNITS.get(props.get("table"), "")
                row |= {"类型": "文字", "值": f"{value} {unit}".strip()}
            rows.append(row)
        return rows

    def _link(self, node_id: str) -> dict:
        n = self.store.get_node(node_id)
        return {"节点": node_id if n else None, "名称": self.node_title(n) if n else node_id}

    def _std(self, value: Any) -> list[dict]:
        """管理环节、责任主体上登记的标准依据（如 GB 5.12、13 号令 A13）→ 对应条款的名称和链接。"""
        refs: list[tuple[str, str]] = []
        if isinstance(value, dict):
            refs = [(k, no) for k, nos in value.items() for no in (nos if isinstance(nos, list) else [nos])]
        elif isinstance(value, str) and " " in value:
            refs = [tuple(value.split(" ", 1))]     # type: ignore[list-item]
        out = []
        for short, no in refs:
            doc = STD_DOCS.get(short)
            link = self._link(f"{doc}#{no}") if doc else {"节点": None, "名称": f"{short} {no}"}
            if not link["节点"]:
                link["名称"] = f"{L.key_cn(short)} {no}"
            out.append(link)
        return out or [{"节点": None, "名称": L.show(value)}]

    def neighbors(self, node: dict, version: int | None) -> dict:
        """相邻节点按关系和方向归拢，并给出一张邻域图的坐标（指向本节点的在左，本节点指向的在右）。"""
        rows = sorted(node["相邻"], key=lambda n: (n["方向"] != "→", n["关系"]))
        groups: dict[tuple[str, str], list] = {}
        for n in rows:
            m = self.store.get_node(n["节点"], version)
            item = n | {"名称": self.node_title(m) if m else (n["名称"] or n["节点"]), "类型": m.type if m else None,
                        "短名称": self.short_title(m) if m else n["节点"]}
            groups.setdefault((n["方向"], n["关系"]), []).append(item)
        listing = [{"方向": d, "关系": rel, "节点": items} for (d, rel), items in groups.items()]
        limit, row_h, gap = 8, 46, 22
        sides = {"←": [], "→": []}
        for g in listing:
            side = sides[g["方向"]]
            taken = sum(len(x["节点"]) for x in side)
            shown = g["节点"][:max(0, limit - taken)]
            if shown:
                side.append({"关系": g["关系"], "节点": shown, "其余": len(g["节点"]) - len(shown)})
            elif side:
                side[-1]["省略组"] = side[-1].get("省略组", 0) + 1
        heights = {}
        for d, side in sides.items():
            y = 30
            for g in side:
                g["y"] = y
                for i, n in enumerate(g["节点"]):
                    n["y"] = y + 14 + i * row_h + 18
                y += 14 + len(g["节点"]) * row_h + gap
            heights[d] = y - gap + 8 if side else 0
        height = max(max(heights.values()), 120)
        for d, side in sides.items():       # 两侧各自在竖直方向居中
            shift = (height - heights[d]) / 2 if side else 0
            for g in side:
                g["y"] += shift
                for n in g["节点"]:
                    n["y"] += shift
        hidden = len(rows) - sum(len(g["节点"]) for side in sides.values() for g in side)
        me = self.store.get_node(node["编号"], version)
        return {"分组": listing, "图": {"左": sides["←"], "右": sides["→"], "高": height, "未画": hidden},
                "总数": len(rows), "本节点": self.short_title(me) if me else node["名称"]}

    # ------------------------------------------------------------ 待确认知识
    def candidates(self) -> list[dict]:
        rows = []
        for n in self.store.nodes(status="candidate"):
            rows.append({"选择": "node:" + n.node_id, "编号": n.node_id, "名称": n.label,
                         "类型": n.type, "置信度": n.confidence, "关系": False})
        for e in self.store.edges():
            if e.status == "candidate":
                rows.append({"选择": "edge:" + e.edge_id, "编号": e.edge_id,
                             "名称": f"{self.title(e.src)} → {self.title(e.dst)}",
                             "类型": e.rel, "置信度": e.confidence, "关系": True})
        return rows

    def with_sources(self, rows: list[dict]) -> list[dict]:
        for row in rows:
            row["出处"] = [self.citation(p["anchor_id"]) for p in self.store.provenance(row["编号"])]
        return rows

    def review_ops(self, selections: list[str], status: str) -> list[dict]:
        ops = []
        for selection in dict.fromkeys(selections):
            kind, identifier = selection.split(":", 1)
            if kind not in ("node", "edge"):
                raise ValueError("未知知识类型")
            obj = (self.store.get_node if kind == "node" else self.store.get_edge)(identifier)
            if not obj or obj.status != "candidate":
                raise ValueError("选中的知识已处理或不存在，请刷新列表")
            data = {k: v for k, v in asdict(obj).items() if k not in INTERNAL}
            ops.append({"op": "upsert_" + kind, kind: data | {"status": status, "origin": "human"}})
        return ops

    # ------------------------------------------------------------ 版本差异
    def diff(self, a: int, b: int) -> list[dict]:
        """比较两个端点快照，避免把中间版本的临时增删当成最终差异。"""
        rows = []
        for kind, getter, key in [("节点", self.store.nodes, "node_id"), ("关系", self.store.edges, "edge_id")]:
            old = {getattr(n, key): asdict(n) for n in getter(version=a)}
            new = {getattr(n, key): asdict(n) for n in getter(version=b)}
            for identifier in sorted(old.keys() | new.keys()):
                x, y = old.get(identifier), new.get(identifier)
                clean = lambda d: {k: v for k, v in (d or {}).items() if k not in INTERNAL}
                delta = differences(clean(x), clean(y))
                if delta:
                    rows.append({"类型": kind, "编号": identifier, "变动": "新增" if not x else "移除" if not y else "修改",
                                 "详情": y or x, "版本": b if y else a, "差异": delta})
        return rows

    def diff_view(self, rows: list[dict], limit: int = 200) -> dict:
        """差异的汇总（各类变动多少处）和前 limit 处明细；明细里的编号换成名称。"""
        summary = Counter((r["变动"], r["类型"], r["详情"].get("type") or r["详情"].get("rel")) for r in rows)
        totals = Counter(r["变动"] + r["类型"] for r in rows)
        order = {"修改": 0, "移除": 1, "新增": 2}
        shown = sorted(rows, key=lambda r: (order[r["变动"]], r["类型"] != "节点"))[:limit]
        for r in shown:
            self.readable_delta(r["差异"])
            d = r["详情"]
            if r["类型"] == "节点":
                r["名称"] = self.node_title(Node(d["node_id"], d["type"], d["label"], d.get("props") or {}))
                r["类别"] = L.cn(d["type"])
            else:
                r["起点名称"], r["终点名称"] = self.title(d["src"], r["版本"]), self.title(d["dst"], r["版本"])
                r["类别"] = L.cn(d["rel"])
        return {"合计": dict(totals), "汇总": [{"变动": a, "类型": k, "类别": L.cn(t), "数量": c}
                                           for (a, k, t), c in sorted(summary.items(), key=lambda x: (order[x[0][0]], x[0][1] != "节点", -x[1]))],
                "明细": shown, "总数": len(rows), "省略": len(rows) - len(shown)}
