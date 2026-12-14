"""服务层：MCP 工具、网页和评测脚本都调用这里。返回值都是可直接序列化成 JSON 的字典，字段用中文，便于小模型阅读。"""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any

import yaml

from .evolve.impact import apply_change_set, impact, new_change_set, reevaluate, reject_change_set
from .reason.check import _get, check_job
from .reason.scope import industry_note
from .store import Node, Store, scope_text, valid_on

STATUS_CN = {
    "satisfied": "满足", "violated": "不满足", "conflict": "材料矛盾", "missing_evidence": "缺证据",
    "unsupported_claim": "声明无佐证", "needs_manual_review": "需人工核验", "needs_onsite": "需现场确认",
    "not_applicable": "不适用", "applicability_unknown": "适用性待确认",
}
SEVERITY_CN = {"blocking": "否决项", "major": "整改项", "minor": "记录项"}
SEARCHABLE = ("Obligation", "Clause", "Threshold", "Incident", "PenaltyCase", "ViolationPattern", "Lesson")
NORM_TYPES = ("Obligation", "Clause", "Threshold")


def _grams(text: str) -> list[str]:
    """中文按单字 + 相邻两字切，英文数字按词切。够用且不依赖分词库。"""
    out: list[str] = []
    for seg in re.findall(r"[一-鿿]+|[A-Za-z0-9.]+", text):
        if seg[0].isascii():
            out.append(seg.lower())
        else:
            out.extend(seg)
            out.extend(seg[i:i + 2] for i in range(len(seg) - 1))
    return out


class Service:
    def __init__(self, store: Store, viewer_base: str | None = None, materials_root: str | None = None) -> None:
        self.store = store
        self.viewer_base = viewer_base
        self.materials_root = materials_root     # 作业材料文件夹的根目录；job_ingest_files 只读这下面的文件夹
        self.finish_hint: str = ""               # 附在“下一步”提示后面的收尾要求（各智能体平台的回答格式不同）
        self.today: str | None = None            # 评测时固定“今天”；平时为空，取系统日期
        self.vectors: Any = None                 # 可选的向量索引（shenru.embed.open_index）；为空时只用关键词检索
        self.reranker: Any = None
        self._reranker_attempted = False
        self._index: tuple[int, list[tuple[Node, Counter[str], int]], Counter[str]] | None = None
        self._violation: tuple[int, Any] | None = None
        self._previewed_versions: dict[str, int] = {}

    # ------------------------------------------------------------ 资产与原文
    def cite(self, anchor_id: str) -> dict[str, Any]:
        """取一个锚点的原文和它所属文件的信息。条款被修改过时，同时给出新旧版本的衔接。"""
        a = self.store.get_anchor(anchor_id)
        node = self.store.get_node(anchor_id)
        if a is None and node is None:
            return {"错误": f"没有这个锚点：{anchor_id}"}
        base = anchor_id.split("@")[0]
        a = a or self.store.get_anchor(base) or {"asset_id": base.split("#")[0], "locator": {}, "text": ""}
        asset = self.store.get_asset(a["asset_id"]) or {}
        is_clause = node is not None and node.type == "Clause"
        out = {
            "锚点": anchor_id, "位置": a["locator"].get("label") or a["locator"],
            "原文": node.props.get("text") if is_clause and node.props.get("text") else a["text"],
            "文件": asset.get("title"), "文号": asset.get("doc_no"), "发布机关": asset.get("issuer"),
            "生效日期": (node.valid_from if is_clause else None) or asset.get("effective_from"),
            "失效日期": (node.valid_to if is_clause else None) or asset.get("effective_to"),
            "状态": asset.get("status"), "来源": asset.get("source_url"),
        }
        if is_clause:
            newer = [self.store.get_node(e.src) for e in self.store.edges(dst=anchor_id, rel="supersedes")]
            older = [self.store.get_node(e.dst) for e in self.store.edges(src=anchor_id, rel="supersedes")]
            if any(newer):
                n = next(x for x in newer if x)
                out["状态"] = "本条已被修改"
                out["修改后的版本"] = {"锚点": n.node_id, "生效日期": n.valid_from, "原文": n.props.get("text"),
                                 "修改依据": n.props.get("amended_by")}
            if any(older):
                o = next(x for x in older if x)
                out["修改前的版本"] = {"锚点": o.node_id, "有效期": f"{o.valid_from} 至 {o.valid_to}", "原文": o.props.get("text")}
        return out

    # ------------------------------------------------------------ 图谱检索
    def _doc_text(self, n: Node) -> str:
        p = n.props
        return " ".join(str(x) for x in (n.label, p.get("summary"), p.get("text"), p.get("title"), p.get("element"),
                                         p.get("subject"), p.get("facts"), p.get("key")) if x)

    def _build_index(self) -> tuple[list[tuple[Node, Counter[str], int]], Counter[str]]:
        v = self.store.current_version()
        if self._index and self._index[0] == v:
            return self._index[1], self._index[2]
        docs, df = [], Counter()
        for t in SEARCHABLE:
            for n in self.store.nodes(t):
                if n.status == "rejected":
                    continue
                tf = Counter(_grams(self._doc_text(n)))
                docs.append((n, tf, sum(tf.values())))
                df.update(tf.keys())
        self._index = (v, docs, df)
        return docs, df

    def _rank(self, query: str, date: str | None, types: list[str] | None) -> list[tuple[float, Node]]:
        """按文字相关度给图谱节点排序（BM25，字和二字词）。date 给定时只留当天有效的。"""
        docs, df = self._build_index()
        q = Counter(_grams(query))
        n_docs = max(len(docs), 1)
        avg = sum(d[2] for d in docs) / n_docs if docs else 1
        scored = []
        for n, tf, length in docs:
            if types and n.type not in types:
                continue
            if not valid_on(n.valid_from, n.valid_to, date):
                continue
            s = 0.0
            for g in q:
                if g in tf:
                    idf = math.log(1 + (n_docs - df[g] + 0.5) / (df[g] + 0.5))
                    s += idf * tf[g] * 2.2 / (tf[g] + 1.2 * (0.25 + 0.75 * length / avg))
            if n.type == "Obligation":
                s *= 1.3  # 义务是整理过的要求，优先于原始条文
            if s > 0:
                scored.append((s, n))
        scored.sort(key=lambda x: -x[0])
        if self.vectors is not None and scored:
            scored = self._fuse(query, date, types, scored)
        return scored

    def _fuse(self, query: str, date: str | None, types: list[str] | None,
              scored: list[tuple[float, Node]], k: int = 20, weight: float = 0.5, depth: int = 60) -> list[tuple[float, Node]]:
        """把关键词排名与向量排名按名次融合（RRF）。只对义务和条款做；其他类型保持关键词得分。
        融合后的得分按“第一名等于关键词第一名的得分”换算，后面按相对得分做的筛选不用改。"""
        sims = self.vectors.similarities(query)
        norm = [(s, n) for s, n in scored if n.node_id in sims]
        rest = [(s, n) for s, n in scored if n.node_id not in sims]
        by_id = {n.node_id: n for _, n in norm}
        vec_ids = []
        for nid in sorted(sims, key=lambda x: -sims[x]):
            n = by_id.get(nid) or self.store.get_node(nid)
            if n is None or (types and n.type not in types) or not valid_on(n.valid_from, n.valid_to, date):
                continue
            by_id[nid] = n
            vec_ids.append(nid)
            if len(vec_ids) >= depth:
                break
        rr: dict[str, float] = {}
        for r, (_, n) in enumerate(norm[:depth]):
            rr[n.node_id] = rr.get(n.node_id, 0.0) + 1 / (k + r)
        for r, nid in enumerate(vec_ids):
            rr[nid] = rr.get(nid, 0.0) + weight / (k + r)
        if not rr:
            return scored
        top_kw = norm[0][0] if norm else scored[0][0]
        scale = top_kw / max(rr.values())
        fused = [(v * scale, by_id[nid]) for nid, v in rr.items()]
        tail = [(min(s, min(x for x, _ in fused) * 0.99), n) for s, n in norm[depth:] if n.node_id not in rr]
        out = fused + tail + rest
        out.sort(key=lambda x: -x[0])
        return out

    def kg_search(self, query: str, date: str | None = None, types: list[str] | None = None,
                  limit: int = 8) -> dict[str, Any]:
        """按文字检索图谱里的义务、条款、阈值、案例。date 给定时只返回当天有效的内容。"""
        scored = self._rank(query, date, types)
        out: dict[str, Any] = {"查询": query, "日期": date}
        if types:
            out["结果"] = [self._brief(n) | {"相关度": round(s, 2)} for s, n in scored[:limit]]
        else:
            # 没指定类型时，规定和案例分开排：长问题的文字容易和案例的事实描述撞上，把条款挤出前几名
            out["结果"] = [self._brief(n) | {"相关度": round(s, 2)} for s, n in scored if n.type in NORM_TYPES][:limit]
            cases = [self._brief(n) | {"相关度": round(s, 2)} for s, n in scored if n.type not in NORM_TYPES][:3]
            if cases:
                out["相关案例"] = cases
        files = self._documents_mentioned(query, date)
        if files:
            out["涉及的文件"] = files
        return out

    def regulation_lookup(self, question: str, date: str | None = None, industry: str | None = None,
                          queries: list[str] | None = None, budget: int = 8500) -> dict[str, Any]:
        """一次取齐法规依据。queries 可传 1--4 条要查的点，只补充依据；budget 为返回字符上限。"""
        from .pack import Pack
        if not self._reranker_attempted:
            self._reranker_attempted = True
            if self.reranker is None:
                from .rerank import open_reranker
                self.reranker = open_reranker()
        return Pack(self).lookup(question, date, industry, today=self.today, queries=queries, budget=budget)

    def next_step(self, text: str) -> str:
        """工具结果末尾的“下一步”提示。finish_hint 由运行环境给（如 Nexent 要求把回答写在 <final_answer> 标签里）。"""
        return text + (self.finish_hint or "")

    def _documents_mentioned(self, query: str, date: str | None) -> list[dict[str, Any]]:
        """问题里点名的文件（含简称，如“13号令”“国标”）的各个版本：何时施行、何时失效、所问日期是否有效、适用范围。"""
        q = re.sub(r"\s+", "", query).replace("—", "-").replace("－", "-")
        docs = self.store.nodes("Document")
        families: set[str] = set()
        for d in docs:
            p = d.props
            names = [d.label, p.get("short"), p.get("family"), p.get("doc_no"), *(p.get("aliases") or [])]
            hit = any(len(x) >= 4 and x in q for x in (re.sub(r"\s+", "", n).replace("—", "-") for n in names if n))
            m = re.search(r"第(\d+)号", p.get("doc_no") or "")      # “13号令”这类简称：前面不能还有数字（否则“3号令”会撞上“13号令”）
            if hit or (m and re.search(rf"(?<!\d){m.group(1)}号令", q)):
                families.add(p.get("family") or d.node_id)
        out = []
        for d in sorted(docs, key=lambda x: x.valid_from or ""):
            p = d.props
            if (p.get("family") or d.node_id) not in families:
                continue
            asset = self.store.get_asset(d.node_id.removeprefix("DOC.")) or {}
            card = {"编号": d.node_id, "名称": d.label, "文号": p.get("doc_no"), "类别": p.get("kind"),
                    "发布日期": asset.get("publish_date"), "施行日期": d.valid_from,
                    "失效日期": d.valid_to or "至今有效"}
            if date:
                card[f"{date} 是否有效"] = "有效" if valid_on(d.valid_from, d.valid_to, date) else (
                    "尚未施行" if d.valid_from and date < d.valid_from else "已失效")
            if p.get("scope_industries"):
                card["只适用于"] = p["scope_industries"]
            if p.get("scope_excluded"):
                card["不适用于"] = scope_text(p["scope_excluded"])
            newer = [e.src for e in self.store.edges(dst=d.node_id, rel="supersedes")]
            older = [e.dst for e in self.store.edges(src=d.node_id, rel="supersedes")]
            if newer:
                card["被替代为"] = newer
            if older:
                card["替代了"] = older
            out.append(card)
        return out

    def _brief(self, n: Node) -> dict[str, Any]:
        p = n.props
        out: dict[str, Any] = {"编号": n.node_id, "类型": n.type, "名称": n.label}
        if n.type == "Obligation":
            out |= {"要求": p.get("summary"), "责任主体": p.get("subject"), "环节": p.get("element"),
                    "阶段": p.get("phase"), "等级": SEVERITY_CN.get(p.get("severity"), p.get("severity")),
                    "条款": f"{p.get('doc')}#{p.get('clause')}"}
        elif n.type == "Clause":
            out |= {"原文": (p.get("text") or "")[:300]}
        elif n.type == "Threshold":
            out |= {"表": p.get("table"), "项": p.get("key"), "值": p.get("value")}
        else:
            out |= {k: v for k, v in p.items() if k in ("summary", "date", "region", "space_type", "hazard", "facts")}
        if n.valid_from or n.valid_to:
            out["有效期"] = f"{n.valid_from or '…'} 至 {n.valid_to or '今'}"
        if n.status != "confirmed":
            out["状态"] = "待确认" if n.status == "candidate" else n.status
        return out

    def kg_node(self, node_id: str, version: int | None = None) -> dict[str, Any]:
        """一个节点的全部信息：属性、出处原文、相邻的节点。"""
        n = self.store.get_node(node_id, version)
        if n is None:
            return {"错误": f"没有这个节点：{node_id}"}
        out = self._brief(n) | {"属性": n.props, "来源方式": n.origin, "图谱版本": n.added_in,
                                "出处": [{"锚点": p["anchor_id"], "原文": p["quote"] or p["text"]} for p in
                                       self.store.provenance(node_id)]}
        nb = []
        for e in self.store.edges(src=node_id, version=version):
            m = self.store.get_node(e.dst, version)
            nb.append({"关系": e.rel, "方向": "→", "节点": e.dst, "名称": m.label if m else None})
        for e in self.store.edges(dst=node_id, version=version):
            m = self.store.get_node(e.src, version)
            nb.append({"关系": e.rel, "方向": "←", "节点": e.src, "名称": m.label if m else None})
        out["相邻"] = nb[:60]
        return out

    def kg_path(self, src: str, dst: str, max_hops: int = 4) -> dict[str, Any]:
        """两个节点之间的最短关系路径（多跳）。"""
        if self.store.get_node(src) is None or self.store.get_node(dst) is None:
            return {"错误": "起点或终点不存在"}
        prev: dict[str, tuple[str, str, str] | None] = {src: None}
        frontier = [src]
        for _ in range(max_hops):
            nxt = []
            for u in frontier:
                steps = [(e.dst, e.rel, "→") for e in self.store.edges(src=u)] + \
                        [(e.src, e.rel, "←") for e in self.store.edges(dst=u)]
                for v, rel, direction in steps:
                    if v not in prev:
                        prev[v] = (u, rel, direction)
                        nxt.append(v)
            if dst in prev:
                break
            frontier = nxt
        if dst not in prev:
            return {"路径": None, "说明": f"{max_hops} 跳内没有连通"}
        hops, cur = [], dst
        while prev[cur] is not None:
            u, rel, direction = prev[cur]  # type: ignore[misc]
            hops.append({"从": u, "关系": rel, "方向": direction, "到": cur})
            cur = u
        return {"路径": hops[::-1], "跳数": len(hops)}

    def kg_stats(self) -> dict[str, Any]:
        nodes = Counter(n.type for n in self.store.nodes())
        edges = Counter(e.rel for e in self.store.edges())
        status = Counter(n.status for n in self.store.nodes())
        return {"图谱版本": self.store.current_version(), "节点": dict(nodes), "关系": dict(edges), "状态": dict(status),
                "版本记录": [{"版本": v["version"], "作者": v["author"], "说明": v["summary"]} for v in self.store.versions()]}

    # ------------------------------------------------------------ 作业核查
    def job_submit(self, job_id: str, title: str, facts: dict[str, Any] | str, kind: str = "permit_check") -> dict[str, Any]:
        """登记（或更新）一次作业的事实。facts 可以是字典或 YAML/JSON 文本。"""
        if isinstance(facts, str):
            facts = yaml.safe_load(facts)
        if not isinstance(facts, dict):
            return {"错误": "facts 需要是一个对象"}
        self.store.put_job(job_id, kind, title, {}, facts)
        self.store.db.commit()
        return {"作业": job_id, "已登记": True, "作业日期": _get(facts, "job.date")}

    def job_ingest_files(self, job_id: str, title: str, folder: str) -> dict[str, Any]:
        """读一个文件夹里的作业材料（docx / xlsx / PDF / 拍照件），识别出事实并登记为一次作业。
        folder 是材料根目录下的子文件夹名。返回识别到的材料、读出的栏目数、读不准或互相矛盾的地方。"""
        from pathlib import Path

        from .assets.jobparse import parse_job_dir
        if not self.materials_root:
            return {"错误": "服务启动时没有指定材料根目录（--materials）"}
        root = Path(self.materials_root).resolve()
        d = (root / folder).resolve()
        if root not in d.parents or not d.is_dir():
            return {"错误": f"材料根目录下没有这个文件夹：{folder}", "可用的文件夹": sorted(p.name for p in root.iterdir() if p.is_dir())[:30]}
        facts = parse_job_dir(d, job_id, store=self.store)
        issues = facts.get("_issues", [])
        low: list[dict[str, Any]] = []
        count = 0

        def walk(x: Any, path: str) -> None:
            nonlocal count
            if isinstance(x, dict) and "v" in x and "a" in x:
                count += 1
                if isinstance(x.get("c"), (int, float)) and x["c"] < 0.85:
                    low.append({"栏目": path, "读到的值": x["v"], "把握": round(x["c"], 2), "位置": x["a"]})
            elif isinstance(x, dict):
                for k, v in x.items():
                    if not k.startswith("_"):
                        walk(v, f"{path}.{k}" if path else k)
            elif isinstance(x, list):
                for i, v in enumerate(x):
                    walk(v, f"{path}[{i}]")

        walk(facts, "")
        self.store.put_job(job_id, "permit_check", title, {"folder": folder}, facts)
        self.store.db.commit()
        files = sorted(p.name for p in d.rglob("*") if p.is_file())
        return {"作业": job_id, "已登记": True, "作业日期": _get(facts, "job.date"), "材料文件": files, "读出的栏目数": count,
                "识别把握较低的栏目（拍照件，建议人工核对）": low[:20],
                "读不出或互相矛盾的地方": [{k: str(v)[:160] for k, v in i.items()} for i in issues][:20],
                "下一步": f'调用 job_check(job_id="{job_id}", detail="problems") 核查'}

    def _resolve_job(self, job_id: str) -> tuple[str | None, list[str]]:
        """作业编号抄错一两个字符时（常见的是字母 O 和数字 0、字母 l 和数字 1 互换）找到本来要的那一个。
        返回 (确定的编号或 None, 现有的相近编号)。"""
        import difflib
        ids = [r["job_id"] for r in self.store.db.execute("SELECT job_id FROM jobs").fetchall()]
        if job_id in ids:
            return job_id, []
        fold = lambda x: re.sub(r"[\s_\-—–]", "", x).upper().replace("0", "O").replace("1", "L").replace("I", "L")
        same = [i for i in ids if fold(i) == fold(job_id)]
        if len(same) == 1:
            return same[0], []
        return None, difflib.get_close_matches(job_id, ids, n=5, cutoff=0.6) or ids[:8]

    def job_check_plain(self, job_id: str, detail: str = "problems") -> dict[str, Any]:
        """给智能体用的核查结果：每条问题写成人能直接读的话，并附一份由程序拼出的答复草稿。"""
        from .plain import report
        found, near = self._resolve_job(job_id.strip())
        if found is None:
            return {"错误": f"没有这个作业：{job_id}", "现有的相近编号": near,
                    "下一步": "核对用户给的作业编号（注意字母 O 和数字 0），用上面列出的正确编号重新调用 job_check；都不是就请用户确认编号。"}
        note = None if found == job_id.strip() else f"调用时写的编号是 {job_id}，库里没有；已按只差写法的 {found} 核查。"
        raw = self.job_check(found, detail)
        if "错误" in raw:
            return raw
        out = report(raw, self.store)
        if note:
            out = {"说明": note, **out}
        out["下一步"] = self.next_step("核查已完成，不要重复调用。请直接作答：以“答复草稿”为准（可以调整措辞和格式，结论、数值、条款不能改），"
                                    "需要时补上条款原文和相似事故。")
        return out

    def job_check(self, job_id: str, detail: str = "problems") -> dict[str, Any]:
        """核查一次作业并给出结论。detail: problems 只列有问题和待确认的；all 全部列出。"""
        try:
            res = check_job(self.store, job_id)
        except KeyError:
            return {"错误": f"没有这个作业：{job_id}"}
        from .reason.check import projected_facts
        job = self.store.get_job(job_id)
        facts = projected_facts(self.store, job["facts"], res["kg_version"]) if job else {}
        rows = res["results"]
        counts = Counter(STATUS_CN[r["status"]] for r in rows)
        show = [r for r in rows if detail == "all" or r["status"] not in ("satisfied", "not_applicable")]
        order = {"blocking": 0, "major": 1, "minor": 2}
        show.sort(key=lambda r: (r["status"] == "needs_onsite", order[r["severity"]], r["obligation"]))
        out = {
            "作业": job_id, "作业日期": res["date"], "结论": res["decision"], "依据文件": res["documents"],
            "图谱版本": res["kg_version"], "统计": dict(counts),
            "明细": [self._finding(job_id, r, res["kg_version"], facts=facts) for r in show],
        }
        if res["note"]:
            out["说明"] = res["note"]
        issues = (job["facts"].get("_issues") or []) if job else []
        if issues:
            out["解析告警"] = [{k: str(v)[:160] for k, v in i.items()} for i in issues[:20]]
        if self.viewer_base:
            out["查看链接"] = f"{self.viewer_base}/job/{job_id}"
        out["下一步"] = self.next_step("核查已完成，不要重复调用。请直接作答：先说结论（" + res["decision"] + "），再按等级逐条说明问题"
                                    "（要求、条款出处和原文、缺少的材料或核对到的事实）。结论以本结果为准，不要自行更改。")
        return out

    def _finding(self, job_id: str, r: dict[str, Any], version: int | None = None, *,
                 facts: dict[str, Any] | None = None) -> dict[str, Any]:
        clause = self.store.get_anchor(r["clause"]) or {}
        f: dict[str, Any] = {
            "义务": r["obligation"], "结果": STATUS_CN[r["status"]], "等级": SEVERITY_CN[r["severity"]],
            "环节": r["element"], "要求": r["summary"],
            "条款": {"锚点": r["clause"], "名称": (clause.get("locator") or {}).get("label"), "原文": clause.get("text")},
        }
        if r.get("kind") == "consistency":
            f["说明"] = "跨材料一致性规则（本系统依据标准的证实方法设定，非条文逐字要求）"
        if r["missing"]:
            f["缺少的材料或字段"] = r["missing"]
        if r["used"] and r["status"] in ("violated", "conflict", "missing_evidence", "unsupported_claim", "needs_manual_review"):
            if facts is None:
                job = self.store.get_job(job_id)
                from .reason.check import projected_facts
                facts = projected_facts(self.store, job["facts"], version) if job else {}
            if r["status"] in ("violated", "conflict", "needs_manual_review"):
                f["核对到的事实"] = {p: self._fact_value(facts, p) for p in r["used"][:32]}
            else:
                unparsed = {p: v for p in r["used"] if p in r["missing"] and isinstance(v := self._fact_value(facts, p), str)}
                if unparsed:
                    f["核对到的事实"] = unparsed
        if r["anchors"]:
            f["材料位置"] = r["anchors"]
        if r["status"] in ("violated", "conflict", "missing_evidence", "unsupported_claim", "needs_manual_review"):
            from .onto.incidents import similar_incidents
            job = self.store.get_job(job_id)
            space = self._space_name(_get(job["facts"], "job.space_type")) if job else None
            sim = similar_incidents(self.store, [r["element"]], space, limit=2)
            if sim:
                f["相似事故"] = sim
        if r["thresholds"]:
            f["用到的阈值"] = [{"编号": t, "值": (self.store.get_node(t, version) or Node(t, "", "")).props.get("value")} for t in r["thresholds"]]
        return f

    def _space_name(self, raw: str | None) -> str | None:
        """把材料里写的空间名称（如“污水调节池”）对到词表里的空间类型。"""
        if not raw:
            return None
        for n in self.store.nodes("SpaceType"):
            if n.label in raw or raw in n.label or any(a in raw or raw in a for a in n.props.get("aliases", [])):
                return n.label
        return None

    @staticmethod
    def _fact_value(facts: dict[str, Any], path: str) -> Any:
        cur: Any = facts
        for part in re.findall(r"[^.\[\]]+|\[\d+\]", path):
            if isinstance(cur, dict) and "v" in cur and set(cur) <= {"v", "a", "c", "raw"}:
                cur = cur["v"]
            if part.startswith("["):
                i = int(part[1:-1])
                cur = cur[i] if isinstance(cur, list) and i < len(cur) else None
            else:
                cur = cur.get(part) if isinstance(cur, dict) else None
            if cur is None:
                return None
        if isinstance(cur, dict) and "v" in cur and set(cur) <= {"v", "a", "c", "raw"}:
            return cur["v"]
        return cur

    def explain(self, job_id: str, obligation: str) -> dict[str, Any]:
        """一条核查结论的完整依据链：义务 → 条款原文 → 证据 → 阈值 → 依赖。"""
        cs = [c for c in self.store.conclusions(job_id) if c["subject"] == obligation]
        if not cs:
            return {"错误": "没有这条结论，请先核查该作业"}
        c = cs[-1]
        version = c["kg_version"]
        f = self._finding(job_id, c["detail"] | {"status": c["status"]}, version)
        links = []
        for edge in self.store.edges(src=obligation, version=version):
            if edge.rel in {"has_threshold", "requires_record"}:
                target = self.store.get_node(edge.dst, version)
                if target:
                    links.append({"关系": edge.rel, "编号": edge.dst, "名称": target.label,
                                  "字段依据": edge.props.get("basis", []),
                                  "出处": [p["anchor_id"] for p in self.store.provenance(edge.edge_id)]})
        if links:
            f["义务引用"] = links
        return {"作业": job_id, "结论编号": c["conclusion_id"], "所依据的图谱版本": c["kg_version"]} | f | {
            "依赖": [{"类别": "图谱节点" if k == "node" else "作业事实", "对象": i} for k, i, _ in self.store.deps_of(c["conclusion_id"])]}

    # ------------------------------------------------------------ 违法情形认定
    def violation_determine(self, facts: str, date: str | None = None, industry: str | None = None,
                            top: int = 3) -> dict[str, Any]:
        """给一段事实和行为日期，认定违反了当时有效的哪些条款，并给出罚则和相似的历史处罚案例。"""
        from .reason.violation import ViolationEngine
        v = self.store.current_version()
        if self._violation is None or self._violation[0] != v:
            self._violation = (v, ViolationEngine(self.store, k=12, tau=0.7))
        engine = self._violation[1]
        date, date_note = engine.resolve_date(date, facts, industry, self.today)
        res = engine.determine(facts, date, industry, top)
        notes = date_note
        if not industry or not industry.strip():
            notes += industry_note(self.store.nodes("Document", on_date=date), industry)
        out = []
        for x in res["violations"]:
            basis = x["penalty_basis"] or x["penalty_basis_from_cases"]
            out.append({
                "违反的条款": {"锚点": x["clause"], "名称": x["label"], "原文": x["text"][:400]},
                "管理环节": x["elements"], "对应义务": [o["summary"] for o in x["obligations"]][:3],
                "把握": {"综合": x["score"]} | x["evidence"],
                "罚则": [{"锚点": b, "名称": (self.store.get_node(b) or Node(b, "", b)).label,
                        "整条原文": self._article_text(b),
                        "来源": "图谱中的罚则关系" if x["penalty_basis"] else "相似案例中政府引用的处罚依据"} for b in basis],
                "相似案例": [{"案例": c["case"], "事实": c["facts"], "说明": c["how"]} for c in x["similar_cases"]],
            })
        return {"行为日期": date, "当时有效且适用的文件": res["documents"], "认定": out,
                "说明": "这是依据条文和历史处罚案例给出的认定建议，供执法人员或企业自查参考，不是处罚决定。"
                       + notes,
                **({"适用提示": notes} if notes else {}),
                "下一步": self.next_step("认定已完成，不要重复调用。请直接作答：违反了哪一条（出处和原文）、依据哪条罚则怎么罚（金额以“整条原文”为准）、"
                                      "有哪些相似案例。只写当时有效的规定。")}

    def violation_determine_plain(self, facts: str, date: str | None = None, industry: str | None = None) -> dict[str, Any]:
        """给智能体用的认定结果：条款写出处，罚则分主次，附一份由程序拼出的答复草稿。"""
        from .plain import violation
        out = violation(self.violation_determine(facts, date, industry), self, facts)
        out["下一步"] = self.next_step("认定已完成，不要重复调用。请直接作答：以“答复草稿”为准（可以调整措辞和格式，条款、金额不能改）。")
        return out

    def _article_text(self, anchor: str, limit: int = 420) -> str:
        """罚则所在整条的原文（处罚幅度写在条的开头，只看某一项会丢掉金额）。"""
        from .pack import Pack, _cut
        art = Pack(self)._article_of(anchor)
        return _cut(art.props.get("text") if art else "", limit)

    # ------------------------------------------------------------ 知识更新
    def update_propose(self, source: str, summary: str, ops: list[dict[str, Any]]) -> dict[str, Any]:
        """提出一个待确认的图谱变更（不会立即生效）。"""
        cs_id = new_change_set(self.store, source, summary, ops)
        return {"变更集": cs_id, "状态": "待确认", "操作数": len(ops)}

    def update_apply(self, change_set_id: str, reviewer: str, expected_version: int | None = None) -> dict[str, Any]:
        """确认一个变更集：校验预览绑定的图谱版本，图谱升版，分析影响，只重算受影响的结论。"""
        cs = self.store.get_change_set(change_set_id)
        if cs is None:
            return {"错误": f"没有这个变更集：{change_set_id}"}
        bound_v = expected_version
        if bound_v is None:
            bound_v = self._previewed_versions.get(change_set_id)
        if bound_v is None:
            op_versions = [op["base_version"] for op in cs.get("ops", []) if isinstance(op, dict) and "base_version" in op]
            if op_versions:
                bound_v = op_versions[0]
        v0 = self.store.current_version()
        try:
            v1 = apply_change_set(self.store, change_set_id, reviewer, expected_version=bound_v)
        except (KeyError, ValueError) as e:
            return {"错误": str(e)}
        self._previewed_versions.pop(change_set_id, None)
        imp = impact(self.store, v0, v1)
        rep = reevaluate(self.store, imp)
        return {
            "变更集": change_set_id, "图谱版本": f"{v0} → {v1}",
            "图谱变化": {k: v for k, v in imp["diff"].items() if v},
            "需要重算": [{"作业": a["job_id"], "义务": a["obligation"], "原因": a["reason"]} for a in imp["affected"]],
            "不受影响": {"结论总数": imp["total_conclusions"], "重算条数": rep["recomputed"],
                       "因有效期未触及而免算": len(imp["spared"])},
            "结论变化": [{"作业": c["job_id"], "对象": c["subject"],
                       "之前": STATUS_CN.get(c["before"], c["before"]), "之后": STATUS_CN.get(c["after"], c["after"])}
                      for c in rep["changes"]],
        }

    def update_preview(self, change_set_id: str) -> dict[str, Any]:
        """确认前预览一个待定变更的影响（不改动图谱和任何结论），并记录预览对应的基准图谱版本。"""
        from .evolve.impact import preview
        try:
            pv = preview(self.store, change_set_id)
        except (KeyError, ValueError) as e:
            return {"错误": str(e)}
        imp = pv["impact"]
        self._previewed_versions[change_set_id] = imp["from"]
        return {
            "变更集": change_set_id, "基准图谱版本": imp["from"],
            "图谱变化": {k: v for k, v in imp["diff"].items() if v},
            "将要重算": [{"作业": a["job_id"], "义务": a["obligation"], "原因": a["reason"]} for a in imp["affected"]],
            "不受影响": {"结论总数": imp["total_conclusions"], "重算条数": pv["recomputed"]},
            "结论将变化": [{"作业": c["job_id"], "对象": c["subject"], "之前": STATUS_CN.get(c["before"], c["before"]),
                        "之后": STATUS_CN.get(c["after"], c["after"])} for c in pv["changes"]],
            "影响说明": self._impact_text(change_set_id, imp, pv),
            "下一步": self.next_step("这只是预览，变更尚未生效。不要重复调用，也不要调用 update_apply（除非用户明确说“确认生效”）。"
                                  "请直接作答：以“影响说明”为准（可以调整措辞，数字和结论不能改）。"),
        }

    def _impact_text(self, change_set_id: str, imp: dict[str, Any], pv: dict[str, Any]) -> str:
        """把影响预览写成几句话：要重算多少条、涉及哪些作业、哪些结论会变。数字由程序数，不让模型自己数。"""
        jobs = sorted({a["job_id"] for a in imp["affected"]})
        lines = [f"变更集 {change_set_id} 目前是“待确认”，还没有生效，现有结论都没有变。",
                 f"如果确认：已保存的 {imp['total_conclusions']} 条核查结论里，有 {len(imp['affected'])} 条依赖被改动的知识、需要重算，"
                 f"涉及 {len(jobs)} 次作业（{'、'.join(jobs[:8])}{'等' if len(jobs) > 8 else ''}）；其余 {imp['total_conclusions'] - len(imp['affected'])} 条不受影响，不会重算。"]
        changes = pv["changes"]
        if changes:
            lines.append(f"重算后结论会改变的有 {len(changes)} 条：")
            groups: dict[tuple[str, str, str], list[str]] = {}
            for c in changes:
                groups.setdefault((c["subject"], c["before"], c["after"]), []).append(c["job_id"])
            for (subject, before, after), js in list(groups.items())[:8]:
                n = self.store.get_node(subject)
                what = subject
                if n is not None and n.props.get("summary"):
                    from .pack import Pack
                    what = f"“{n.props['summary']}”（{Pack(self)._source(n.props.get('doc', '') + '#' + n.props.get('clause', ''))}）"
                lines.append(f"- {what}：由“{STATUS_CN.get(before, before)}”变为“{STATUS_CN.get(after, after)}”，"
                             f"共 {len(js)} 次作业（{'、'.join(js[:8])}{'等' if len(js) > 8 else ''}）")
            if len(groups) > 8:
                lines.append(f"（另有 {len(groups) - 8} 组，见“结论将变化”）")
        else:
            lines.append("重算后没有任何一条结论会改变（按现有作业材料里的数值，新旧值的判定结果相同）。")
        return "\n".join(lines)

    def update_reject(self, change_set_id: str, reviewer: str, reason: str = "") -> dict[str, Any]:
        try:
            reject_change_set(self.store, change_set_id, reviewer, reason)
        except (KeyError, ValueError) as e:
            return {"错误": str(e)}
        self._previewed_versions.pop(change_set_id, None)
        return {"变更集": change_set_id, "状态": "已驳回"}

    def feedback_submit(self, target: str, correction: dict[str, Any], by: str, note: str = "") -> dict[str, Any]:
        """对图谱里某个节点提出纠错或企业内部设定调整。阈值节点的企业反馈只改企业报警设定值（enterprise_value），不改法定阈值。"""
        n = self.store.get_node(target)
        if n is None:
            return {"错误": f"没有这个节点：{target}"}
        unit = {"gas_alarm_ppm": "ppm", "gas_alarm_mgm3": "mg/m³"}.get(n.props.get("table"), "")
        name = f"{n.props.get('key')}报警值（{unit}）" if n.type == "Threshold" and n.props.get("key") else n.label
        in_props = dict(correction.get("props") or {})
        changed: dict[str, dict[str, Any]] = {}
        if n.type == "Threshold":
            if correction.get("status") == "rejected" or "valid_to" in correction or "valid_from" in correction:
                return {"错误": "企业反馈不能停用或变更法定阈值的有效期；法规标准修订须凭正式修改单办理"}
            stat_val = n.props.get("value")
            merged_props = dict(n.props)
            if "enterprise_value" in in_props or "value" in in_props:
                proposed = in_props.pop("enterprise_value", in_props.pop("value", None))
                if not isinstance(proposed, (int, float)) or isinstance(proposed, bool) or proposed <= 0:
                    return {"错误": f"企业报警设定值必须是大于 0 的数字，收到：{proposed!r}"}
                if isinstance(stat_val, (int, float)) and proposed > stat_val:
                    return {"错误": (f"企业反馈只能设置不宽于国家标准的企业报警设定值，不能放宽法定底线"
                                     f"（{n.props.get('key')}法定限值为 {stat_val:g} {unit}，建议值 {proposed:g} {unit} 宽于法定值；"
                                     "若属标准修订须凭正式法源办理）")}
                cur_ent = n.props.get("enterprise_value", stat_val)
                if proposed != cur_ent:
                    merged_props["enterprise_value"] = proposed
                    changed["enterprise_value"] = {"现在": cur_ent, "建议改为": proposed}
            for k, v in in_props.items():
                if k != "value" and n.props.get(k) != v:
                    merged_props[k] = v
                    changed[k] = {"现在": n.props.get(k), "建议改为": v}
        else:
            merged_props = n.props | in_props
            changed = {k: {"现在": n.props.get(k), "建议改为": v} for k, v in in_props.items() if n.props.get(k) != v}
        for k in ("valid_from", "valid_to", "status", "label"):
            if k in correction and correction[k] != getattr(n, k):
                changed[k] = {"现在": getattr(n, k), "建议改为": correction[k]}
        node = {"node_id": n.node_id, "type": n.type, "label": correction.get("label", n.label),
                "props": merged_props,
                "valid_from": correction.get("valid_from", n.valid_from), "valid_to": correction.get("valid_to", n.valid_to),
                "status": correction.get("status", n.status), "origin": "human", "confidence": n.confidence}
        v_base = self.store.current_version()
        res = self.update_propose(f"会话反馈（{by}）", note or f"对 {target} 的纠错",
                                  [{"op": "upsert_node", "node": node, "base_version": v_base, "base_rev": n.rev}])
        pv = self.update_preview(res["变更集"])
        pv.pop("下一步", None)
        pv["将要重算"] = f"{len(pv['将要重算'])} 条（明细用 update_preview 查看）"
        what = "；".join(f"{name if k in ('value', 'enterprise_value') else k} 现在是 {v['现在']}，建议改为 {v['建议改为']}" for k, v in changed.items()) or "没有实际改动"
        gate = ""
        if n.type == "Threshold" and "enterprise_value" in changed:
            users = [o for e in self.store.edges(dst=n.node_id, rel="has_threshold")
                     if (o := self.store.get_node(e.src)) is not None and o.props.get("severity") == "blocking"]
            if users:
                clauses = "、".join(sorted({str(o.props.get("clause") or o.node_id) for o in users}))
                stat_val = n.props.get("value")
                gate = (f"\n注意：国家标准法定准入底线（{clauses}）保持 {stat_val:g} {unit} 不变；"
                        "本次修改仅收紧企业内部报警设定值（只影响设备报警设置核查项），放宽法定限值须有标准修订依据。")
        draft = (f"已登记修改建议：{what}（提出人：{by}）。\n" + pv.pop("影响说明") + gate
                 + "\n这是用户提出的建议值，不是法规限值的变更；需要用户明确说“确认生效”才会应用。")
        return res | {"对象": {"编号": n.node_id, "名称": name}, "改动": changed, "答复草稿": draft, "影响预览": pv,
                      "下一步": self.next_step("变更已登记为“待确认”，尚未生效；不需要再调用 update_preview。"
                                            "请直接作答：以“答复草稿”为准（可以调整措辞，数字和结论不能改）。用户明确说“确认生效”后才能调用 update_apply。")}

    def pending_changes(self) -> dict[str, Any]:
        rows = self.store.db.execute(
            "SELECT change_set_id, source, summary, created_at FROM change_sets WHERE status = 'pending' ORDER BY created_at").fetchall()
        return {"待确认": [dict(r) for r in rows]}
