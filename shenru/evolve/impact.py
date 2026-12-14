"""知识更新后的影响分析与选择性重算。

思路：每个结论在产生时登记了它依赖的图谱节点和事实（依赖台账）。知识更新落成一个图谱新版本后，
1. 比较新旧版本，得到新增、修改、移除的节点；
2. 修改/移除的节点 → 查台账，找到依赖它的结论；再判断这次修改对该作业是否有实际影响
   （例如只改了有效期，而作业日期仍在有效期内，就不受影响）；
3. 新增的义务不在任何台账里 → 对每个作业只做“是否适用”的确定性判断，适用才需要新增结论；
4. 只重算受影响的（作业, 义务），其余结论原样保留。
verify_against_full 用“全量重算”来验证选择性重算没有漏改、错改。
"""
from __future__ import annotations

import time
import uuid
from typing import Any

from ..reason.check import _get, applicable_docs, check_job, prepare_facts, tables_on
from ..reason.expr import Evaluator
from ..store import Edge, Node, Store, valid_on


def new_change_set(store: Store, source: str, summary: str, ops: list[dict[str, Any]]) -> str:
    cs_id = f"CS-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    store.put_change_set(cs_id, source, summary, ops)
    store.db.commit()
    return cs_id


def apply_change_set(store: Store, change_set_id: str, author: str, review: dict[str, Any] | None = None,
                     *, expected_version: int | None = None) -> int:
    """确认并应用一个待定变更集，产生图谱新版本。返回新版本号。"""
    cs = store.get_change_set(change_set_id)
    if cs is None:
        raise KeyError(change_set_id)
    if cs["status"] != "pending":
        raise ValueError(f"变更集 {change_set_id} 状态为 {cs['status']}，不能再次应用")
    cur_v = store.current_version()
    if expected_version is not None and cur_v != expected_version:
        raise ValueError(f"预览绑定的图谱版本为第 {expected_version} 版，当前已升至第 {cur_v} 版；请重新预览确认最新影响后再应用")
    for op in cs["ops"]:
        if op.get("op") == "upsert_node":
            node_spec = op["node"]
            if "base_rev" in op:
                cur_node = store.get_node(node_spec["node_id"])
                if cur_node is None or cur_node.rev != op["base_rev"]:
                    raise ValueError(
                        f"节点 {node_spec['node_id']} 在提案后已被其他变更修改（提案基准修订 {op['base_rev']}，"
                        f"当前修订 {cur_node.rev if cur_node else '已移除'}），请基于当前版本重新提交"
                    )
            if node_spec.get("type") == "Threshold":
                p = node_spec.get("props") or {}
                if "enterprise_value" in p and isinstance(p.get("value"), (int, float)):
                    ev = p["enterprise_value"]
                    if not isinstance(ev, (int, float)) or isinstance(ev, bool) or ev <= 0 or ev > p["value"]:
                        raise ValueError(f"企业报警设定值（{ev}）不能宽于国家标准法定限值（{p['value']}）或小于等于 0")
    with store.tx():
        v = store.new_version(author, cs["summary"], change_set_id)
        for op in cs["ops"]:
            kind = op["op"]
            if kind == "upsert_node":
                store.upsert_node(Node(**op["node"]), v)
                for anchor in op.get("anchors", []):
                    store.add_provenance(op["node"]["node_id"], anchor["anchor_id"], anchor.get("quote", ""))
            elif kind == "remove_node":
                store.remove_node(op["node_id"], v)
            elif kind == "upsert_edge":
                store.upsert_edge(Edge(**op["edge"]), v)
            elif kind == "remove_edge":
                store.remove_edge(op["edge_id"], v)
            elif kind == "set_validity":
                n = store.get_node(op["node_id"])
                if n is None:
                    raise KeyError(op["node_id"])
                n.valid_from = op.get("valid_from", n.valid_from)
                n.valid_to = op.get("valid_to", n.valid_to)
                store.upsert_node(n, v)
            else:
                raise ValueError(f"未知操作: {kind}")
        store.set_change_set_status(change_set_id, "applied", (review or {}) | {"by": author, "version": v, "base_version": cur_v})
    return v


def reject_change_set(store: Store, change_set_id: str, author: str, reason: str = "") -> None:
    cs = store.get_change_set(change_set_id)
    if cs is None:
        raise KeyError(change_set_id)
    if cs["status"] != "pending":
        raise ValueError(f"变更集 {change_set_id} 状态为 {cs['status']}，不能驳回")
    store.set_change_set_status(change_set_id, "rejected", {"by": author, "reason": reason})
    store.db.commit()


def _job_env(store: Store, job: dict[str, Any], version: int) -> tuple[str | None, dict[str, Any], Evaluator]:
    date = _get(job["facts"], "job.date")
    ctx = job["facts"].get("job", {})
    docs = applicable_docs(store, {k: _get(ctx, k) for k in ctx}, date, version)
    tables, _ = tables_on(store, date, version)
    derive = [r for p in docs.values() for r in (p.get("derive") or [])]
    return date, docs, Evaluator(prepare_facts(job["facts"], derive, tables), tables)


def impact(store: Store, v_from: int, v_to: int) -> dict[str, Any]:
    """从图谱版本 v_from 到 v_to，哪些（作业, 义务）结论需要重算，各自为什么。"""
    diff = store.diff(v_from, v_to)
    affected: dict[tuple[str, str], str] = {}
    spared: list[dict[str, str]] = []
    not_applicable: list[dict[str, str]] = []
    jobs = {j["job_id"]: j for j in store.jobs()}

    conclusions = store.conclusions()
    current = {c["conclusion_id"]: c for c in conclusions if c["subject"] != "DECISION"}

    def conclusions_on(node_ids: list[str]) -> list[dict[str, Any]]:
        return [current[i] for i in store.conclusions_depending_on("node", node_ids) if i in current]

    envs: dict[str, tuple[str | None, dict[str, Any], Evaluator]] = {}

    def env(job: dict[str, Any]) -> tuple[str | None, dict[str, Any], Evaluator]:
        if job["job_id"] not in envs:
            envs[job["job_id"]] = _job_env(store, job, v_to)
        return envs[job["job_id"]]

    # 1) 修改或移除的节点
    for nid in diff["nodes_modified"] + diff["nodes_removed"]:
        old, new = store.get_node(nid, v_from), store.get_node(nid, v_to)
        for c in conclusions_on([nid]):
            job = jobs[c["job_id"]]
            date = _get(job["facts"], "job.date")
            if old and new and (old.type, old.props, old.status) == (new.type, new.props, new.status):
                # 只有有效期变了：作业日期两边的有效性没变，就不受影响
                if valid_on(old.valid_from, old.valid_to, date) == valid_on(new.valid_from, new.valid_to, date):
                    spared.append({"job_id": c["job_id"], "obligation": c["subject"], "node": nid,
                                   "reason": f"只是有效期调整，作业日期 {date} 的适用性不变"})
                    continue
            if old and new and old.type == "Threshold" and new.type == "Threshold":
                old_stat = {k: v for k, v in old.props.items() if k != "enterprise_value"}
                new_stat = {k: v for k, v in new.props.items() if k != "enterprise_value"}
                if (old_stat, old.status, old.valid_from, old.valid_to) == (new_stat, new.status, new.valid_from, new.valid_to):
                    ob_node = store.get_node(c["subject"], v_to)
                    expr_src = ((ob_node.props.get("check") or "") + " " + (ob_node.props.get("applies_when") or "")) if ob_node else ""
                    if "enterprise_alarm_" not in expr_src:
                        spared.append({"job_id": c["job_id"], "obligation": c["subject"], "node": nid,
                                       "reason": "仅调整企业报警设定值，法定准入阈值未变"})
                        continue
            what = "被移除" if new is None else "内容已修改"
            affected[(c["job_id"], c["subject"])] = f"依赖的 {nid} {what}"

    # 2) 新增、转为确认或有效期扩大的义务，可能还没有旧结论可查。
    saved = {(c["job_id"], c["subject"]) for c in current.values()}
    for nid in diff["nodes_added"] + diff["nodes_modified"]:
        n = store.get_node(nid, v_to)
        if n is None or n.type != "Obligation" or n.status != "confirmed":
            continue
        for job in jobs.values():
            if (job["job_id"], nid) in saved:
                continue
            date, docs, ev = env(job)
            if not valid_on(n.valid_from, n.valid_to, date) or n.props.get("doc") not in docs:
                continue
            if ev.eval(n.props.get("applies_when") or "").value is False:
                not_applicable.append({"job_id": job["job_id"], "obligation": nid})   # 只需登记“不适用”，不必核对证据
                continue
            affected[(job["job_id"], nid)] = "新增义务对该作业适用"

    # 3) 文件范围可从排除变为纳入，也可相反；没有逐条结论的作业也有总体结论。
    revisions = diff["nodes_added"] + diff["nodes_modified"] + diff["nodes_removed"]
    changed_docs = set()
    coverage_changed = False
    for nid in revisions:
        node = store.get_node(nid, v_to) or store.get_node(nid, v_from)
        if node.type == "Document":
            changed_docs.add(nid.removeprefix("DOC."))
        if node.type == "Obligation":
            coverage_changed = True
    if changed_docs:
        existing = [o for o in store.nodes("Obligation", version=v_to, status="confirmed")
                    if o.props["doc"] in changed_docs and o.node_id not in diff["nodes_added"]]
        for job in jobs.values():
            date, docs, _ = env(job)
            for ob in existing:
                key = (job["job_id"], ob.node_id)
                if key in saved or (ob.props["doc"] in docs and valid_on(ob.valid_from, ob.valid_to, date)):
                    affected[key] = f"文件 {ob.props['doc']} 的适用范围或推导规则已修改"

    # 无逐条结论可命中时，用已保存的各项状态汇总一次，不重新核对材料。
    # 仅在结论、理由或筛得的文件发生变化时写入新的总体结论。
    scheduled = {j for j, _ in affected} | {r["job_id"] for r in not_applicable}
    refresh_jobs = []
    for c in conclusions:
        if c["subject"] != "DECISION" or c["job_id"] in scheduled:
            continue
        detail = c["detail"]
        if not changed_docs and not (coverage_changed and (c["status"] == "无法判断" or not detail.get("counts"))):
            continue
        updated = check_job(store, c["job_id"], only=set(), version=v_to, persist=False)
        if (c["status"], detail.get("note"), detail.get("documents")) != (
                updated["decision"], updated["note"], updated["documents"]):
            refresh_jobs.append(c["job_id"])

    total = len(current)
    return {
        "from": v_from, "to": v_to, "diff": diff,
        "affected": [{"job_id": j, "obligation": o, "reason": r} for (j, o), r in sorted(affected.items())],
        "refresh_jobs": sorted(refresh_jobs), "spared": spared, "not_applicable_new": not_applicable, "total_conclusions": total,
    }


def reevaluate(store: Store, imp: dict[str, Any]) -> dict[str, Any]:
    """只重算受影响的（作业, 义务），返回前后变化。"""
    before = {(c["job_id"], c["subject"]): c["status"] for c in store.conclusions()}
    by_job: dict[str, set[str]] = {j: set() for j in imp.get("refresh_jobs", [])}
    for a in imp["affected"] + imp.get("not_applicable_new", []):
        by_job.setdefault(a["job_id"], set()).add(a["obligation"])
    for job_id, obs in by_job.items():
        check_job(store, job_id, only=obs)
    after = {(c["job_id"], c["subject"]): c["status"] for c in store.conclusions()}
    changes = []
    for key in sorted(set(before) | set(after)):
        b, a = before.get(key), after.get(key)
        if b != a:
            changes.append({"job_id": key[0], "subject": key[1], "before": b, "after": a})
    return {"recomputed": len(imp["affected"]), "total": imp["total_conclusions"], "changes": changes}


def full_recheck(store: Store) -> dict[tuple[str, str], str]:
    """全量重算（不落库），作为选择性重算的对照真值。"""
    out: dict[tuple[str, str], str] = {}
    for job in store.jobs():
        res = check_job(store, job["job_id"], persist=False)
        for r in res["results"]:
            out[(job["job_id"], r["obligation"])] = r["status"]
        out[(job["job_id"], "DECISION")] = res["decision"]
    return out


def verify_against_full(store: Store) -> dict[str, Any]:
    """当前落库的结论是否与全量重算完全一致。"""
    current = {(c["job_id"], c["subject"]): c["status"] for c in store.conclusions()}
    truth = full_recheck(store)
    wrong = [{"key": list(k), "stored": current.get(k), "truth": truth.get(k)}
             for k in sorted(set(current) | set(truth)) if current.get(k) != truth.get(k)]
    return {"consistent": not wrong, "checked": len(truth), "mismatches": wrong}


def clone(store: Store) -> Store:
    """复制一份隔离库，用来做对照实验而不动原库。"""
    return store.clone()


def preview(store: Store, change_set_id: str) -> dict[str, Any]:
    """确认之前先看影响：在一份内存副本上应用变更集并重算，返回会发生的变化；原库不动。"""
    sandbox = clone(store)
    try:
        v0 = sandbox.current_version()
        v1 = apply_change_set(sandbox, change_set_id, "preview")
        imp = impact(sandbox, v0, v1)
        rep = reevaluate(sandbox, imp)
        return {"impact": imp, "changes": rep["changes"], "recomputed": rep["recomputed"]}
    finally:
        sandbox.close()
