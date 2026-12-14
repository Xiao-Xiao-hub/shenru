"""作业材料核查：在“当时有效、对本次作业适用”的义务上逐条核对证据，给出结论并登记依赖。

每条义务的核查结果：
  satisfied           证据满足
  violated            证据表明不满足
  conflict            表单里勾选“已做到”，但其他材料表明没做到（材料矛盾）
  missing_evidence    缺证据，无法判断
  unsupported_claim   表单里勾选“已做到”，但找不到支撑记录（声明无佐证）
  needs_onsite        只能现场确认，材料证明不了
  not_applicable      本次作业不适用
  applicability_unknown  缺少判断是否适用所需的信息
"""
from __future__ import annotations

import copy
from typing import Any

from ..store import Node, Store, valid_on
from .expr import Evaluator, Result
from .scope import industry_note, scope_reason

BLOCKING_FAIL = {"violated", "conflict"}
BLOCKING_OPEN = {"missing_evidence", "unsupported_claim", "needs_manual_review", "applicability_unknown"}


def _get(d: Any, path: str) -> Any:
    for p in path.split("."):
        if isinstance(d, dict) and "v" in d and set(d) <= {"v", "a", "c", "raw"}:
            d = d["v"]
        if not isinstance(d, dict) or p not in d:
            return None
        d = d[p]
    if isinstance(d, dict) and "v" in d and set(d) <= {"v", "a", "c", "raw"}:
        return d["v"]
    return d


def _normalize_units_in_facts(f: dict[str, Any]) -> None:
    from ..assets.forms import UnitError, convert, field_units

    def norm_leaf(node: Any, path: str) -> Any:
        allowed = field_units(path)
        if not allowed:
            return node
        gas = path.rsplit(".", 1)[-1]
        kind = "gas_number" if gas in ("H2S", "CO") and path.startswith("gas.") else "number"
        if isinstance(node, dict) and "v" in node and set(node) <= {"v", "a", "c", "raw"}:
            val = node["v"]
            if isinstance(val, str) and val.strip():
                try:
                    num = convert(val, kind, gas=gas, allowed_units=allowed)
                    return {**node, "v": num, "raw": node.get("raw") or val}
                except (UnitError, ValueError):
                    return node
            return node
        if isinstance(node, str) and node.strip():
            try:
                num = convert(node, kind, gas=gas, allowed_units=allowed)
                return {"v": num, "raw": node}
            except (UnitError, ValueError):
                return node
        return node

    gas_sec = f.get("gas")
    if isinstance(gas_sec, dict):
        for stage in ("initial", "recheck", "during", "reentry", "pre_entry"):
            rows = _get({"x": gas_sec.get(stage)}, "x")
            if isinstance(rows, list):
                for idx, row in enumerate(rows):
                    if isinstance(row, dict):
                        for key in ("O2", "LEL", "H2S", "CO"):
                            if key in row:
                                row[key] = norm_leaf(row[key], f"gas.{stage}.{idx}.{key}")
    for path in ("equipment.lighting_voltage", "equipment.detector.alarm.O2_low", "equipment.detector.alarm.O2_high",
                 "equipment.detector.alarm.LEL", "equipment.detector.alarm.H2S", "equipment.detector.alarm.CO", "job.depth_m"):
        parts = path.split(".")
        cur: Any = f
        for p in parts[:-1]:
            if isinstance(cur, dict) and "v" in cur and set(cur) <= {"v", "a", "c", "raw"}:
                cur = cur["v"]
            if not isinstance(cur, dict) or p not in cur:
                cur = None
                break
            cur = cur[p]
        if isinstance(cur, dict) and parts[-1] in cur:
            cur[parts[-1]] = norm_leaf(cur[parts[-1]], path)


def prepare_facts(facts: dict[str, Any], derive: list[dict[str, Any]] | None = None,
                  tables: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """补上由材料确定性推出的事实：进入前最后一次检测、本次作业的相关人员、由作业内容推出的情境。"""
    f = copy.deepcopy(facts)
    _normalize_units_in_facts(f)
    gas = f.setdefault("gas", {})
    vent = f.get("ventilation")
    if isinstance(vent, dict) and _get(vent, "continuous_mechanical") is None:
        cont, mech = _get(vent, "continuous"), _get(vent, "mechanical")
        if isinstance(cont, bool) and isinstance(mech, bool):
            vent["continuous_mechanical"] = {"v": bool(cont and mech)}
    hazards = _get(f, "risk.hazards") or []
    gases = _get(f, "risk.gases") or []
    permit_haz = _get(f, "permit.hazards") or ""
    has_gas_explosive = (
        any(isinstance(h, str) and ("燃爆" in h or ("爆炸" in h and "粉尘" not in h)) for h in (hazards if isinstance(hazards, list) else [hazards]))
        or any(isinstance(g, str) and any(k in g for k in ("甲烷", "沼气", "氢气", "乙炔", "可燃")) for g in (gases if isinstance(gases, list) else [gases]))
        or (isinstance(permit_haz, str) and ("燃爆" in permit_haz or ("爆炸" in permit_haz and "粉尘" not in permit_haz)))
    )
    if has_gas_explosive and _get(f, "job.explosive_risk") is not True:
        f.setdefault("job", {})["explosive_risk"] = {"v": True}
    job_sec = f.setdefault("job", {})
    if isinstance(job_sec, dict):
        ints = _get(job_sec, "interruptions")
        ia = job_sec.get("interrupted_at")
        if not ints and _get({"x": ia}, "x"):
            single: dict[str, Any] = {"interrupted_at": ia}
            if _get(job_sec, "reentry_at") is not None:
                single["reentry_at"] = job_sec["reentry_at"]
            if isinstance(vent, dict) and "reentry" in vent:
                single["ventilated"] = vent["reentry"]
            job_sec["interruptions"] = [single]
            ints = job_sec["interruptions"]
        if _get(job_sec, "interrupted") is None and isinstance(ints, list) and len(ints) > 0:
            job_sec["interrupted"] = {"v": True}
    if "other_tested" not in gas and isinstance(_get(gas, "other_readings"), list):
        names = []
        for row in _get(gas, "other_readings") or []:
            if isinstance(row, dict):
                g = _get(row, "gas")
                if isinstance(g, str) and g.strip() and g.strip() not in names:
                    names.append(g.strip())
        if names:
            gas["other_tested"] = names
    if "pre_entry" not in gas or _get(gas, "pre_entry") is None:
        recheck_rows = _get(gas, "recheck")
        initial_rows = _get(gas, "initial")
        if isinstance(recheck_rows, list) and len(recheck_rows) > 0:
            gas["pre_entry"] = gas["recheck"]
        elif isinstance(initial_rows, list) and len(initial_rows) > 0:
            gas["pre_entry"] = gas["initial"]
    people = f.setdefault("people", {})
    permit = f.get("permit", {})
    if "operation" not in people and permit:
        seen: list[dict[str, Any]] = []

        def add(name: Any, role: str) -> None:
            n = _get({"x": name}, "x")
            if isinstance(n, str) and n.strip() and all(p["name"] != n for p in seen):
                seen.append({"name": n, "role": role})

        add(permit.get("supervisor"), "作业负责人")
        add(permit.get("attendant"), "监护人")
        ops = _get({"x": permit.get("operators")}, "x") or []
        for o in ops if isinstance(ops, list) else [ops]:
            add(o, "作业人")
        add(_get(permit, "approver.name"), "作业审批人")
        if seen:
            people["operation"] = seen
    ev = Evaluator(f, tables)
    for rule in derive or []:
        section, key = rule["set"].split(".", 1)
        if _get(f, rule["set"]) is None and ev.eval(rule["when"]).value is True:
            f.setdefault(section, {})[key] = {"v": True, "a": rule.get("basis_anchor")}
    return f


def projected_facts(store: Store, raw_facts: dict[str, Any], version: int | None = None) -> dict[str, Any]:
    """按指定图谱版本对原始作业事实做与 check_job 一致的派生投影（含文档 derive 规则与当日阈值表）。"""
    ctx = raw_facts.get("job", {})
    date = _get(raw_facts, "job.date")
    docs = applicable_docs(store, {k: _get(ctx, k) for k in ctx}, date, version)
    tables, _ = tables_on(store, date, version)
    derive = [r for p in docs.values() for r in (p.get("derive") or [])]
    return prepare_facts(raw_facts, derive, tables)


def default_gas_bounds(store: Store | None = None) -> dict[str, tuple[float | None, float | None, str]]:
    """逐气体合格/超限判定上下界：{键: (下限, 上限, 单位)}，供核查与答复草稿共用。"""
    h2s_max: float = 7
    co_max: float = 25
    if store is not None:
        for n in store.nodes("Threshold", status="confirmed"):
            if n.props.get("table") == "gas_alarm_ppm" and isinstance(n.props.get("value"), (int, float)):
                if n.props.get("key") == "硫化氢":
                    h2s_max = n.props["value"]
                elif n.props.get("key") == "一氧化碳":
                    co_max = n.props["value"]
    return {
        "O2": (19.5, 23.5, "%"),
        "LEL": (None, 10, "%LEL"),
        "H2S": (None, h2s_max, "ppm"),
        "CO": (None, co_max, "ppm"),
    }


def assess_gas_reading(key: str, val: Any,
                       bounds: dict[str, tuple[float | None, float | None, str]]) -> tuple[str, str]:
    """判定单个检测点单项气体读数的状态（合格/超限/缺证）及草稿标注后缀。"""
    if val in (None, "", "未填写", "（空）"):
        return "缺证", "（缺证）"
    if isinstance(val, bool):
        return "缺证", "（缺证）"
    try:
        num = float(val)
    except (ValueError, TypeError):
        return "缺证", "（缺证：单位或数值待核验）"
    low, high, unit = bounds[key]
    space = "" if unit == "%" else " "
    if low is not None and num < low:
        return "超限", f"（超限：低于下限 {low:g}{space}{unit}）"
    if high is not None and num > high:
        return "超限", f"（超过限值 {high:g}{space}{unit}）"
    return "合格", "（合格）"


def tables_on(store: Store, date: str | None, version: int | None = None) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """date 当天有效的阈值表，以及 "表:键" → 阈值节点编号 的对照（用于登记依赖）。"""
    tables: dict[str, dict[str, Any]] = {}
    index: dict[str, str] = {}
    for n in store.nodes("Threshold", version=version, status="confirmed", on_date=date):
        tbl, key, stat_val = n.props["table"], n.props["key"], n.props["value"]
        tables.setdefault(tbl, {})[key] = stat_val
        index[f"{tbl}:{key}"] = n.node_id
        if tbl in ("gas_alarm_ppm", "gas_alarm_mgm3"):
            ent_tbl = tbl.replace("gas_alarm_", "enterprise_alarm_")
            ent_val = n.props.get("enterprise_value")
            eff_val = min(stat_val, ent_val) if isinstance(ent_val, (int, float)) and not isinstance(ent_val, bool) else stat_val
            tables.setdefault(ent_tbl, {})[key] = eff_val
            index[f"{ent_tbl}:{key}"] = n.node_id
    return tables, index


def applicable_docs(store: Store, job_ctx: dict[str, Any], date: str | None, version: int | None = None) -> dict[str, dict[str, Any]]:
    """当天有效、且行业范围不排除本次作业的文件。"""
    if not date:
        return {}
    return {d.node_id.removeprefix("DOC."): d.props for d in store.nodes("Document", version=version, on_date=date)
            if not scope_reason(d, job_ctx.get("industry"))}


def coverage_note(date: str | None, industry: str | None, documents: list[Node], modeled: set[str],
                  results: list[dict[str, Any]], decision: str) -> str:
    notes = []
    if decision == "无法判断":
        if not results or all(r["status"] == "not_applicable" for r in results):
            notes.append("没有可核查的义务。")
        if not date:
            notes.append("未提供作业日期，无法选取当天有效的规范。")
        elif results:
            statuses = {r["status"] for r in results}
            if "needs_onsite" in statuses:
                notes.append("有适用要求只能现场核验，现有材料不足以确认能否作业。")
            elif "applicability_unknown" in statuses:
                notes.append("材料不足以确认义务的适用条件。")
            elif statuses & BLOCKING_OPEN:
                notes.append("适用要求均缺少可判定的材料证据。")
            else:
                notes.append("本次作业不满足任何已建义务的适用条件。")
        else:
            notes.append("当前范围内没有已确认且当日有效的核查义务。")
            for d in documents:
                if d.node_id.removeprefix("DOC.") not in modeled:
                    continue
                if d.valid_from and date < d.valid_from:
                    notes.append(f"作业日期早于《{d.label}》施行日 {d.valid_from}。")
                elif d.valid_to and date >= d.valid_to:
                    notes.append(f"《{d.label}》自 {d.valid_to} 失效。")
                else:
                    notes.append(scope_reason(d, industry))
    in_force = [d for d in documents if date and valid_on(d.valid_from, d.valid_to, date)]
    notes.append(industry_note(in_force, industry))
    return "".join(notes)


def evaluate_obligation(ob_props: dict[str, Any], ev: Evaluator) -> tuple[str, Result | None, Result | None]:
    ra = ev.eval(ob_props.get("applies_when") or "")
    if ra.value is False:
        return "not_applicable", ra, None
    if ra.value is None:
        return "applicability_unknown", ra, None
    if not ob_props.get("check"):
        return "needs_onsite", ra, None
    rc = ev.eval(ob_props["check"])
    claimed = False
    if ob_props.get("claim"):
        claimed = _get(ev.facts, ob_props["claim"]) in (True, "是")
        rc.used.add(ob_props["claim"])
    if rc.value is True:
        return "satisfied", ra, rc
    if rc.value is False:
        return ("conflict" if claimed else "violated"), ra, rc
    if rc.manual_review:
        return "needs_manual_review", ra, rc
    return ("unsupported_claim" if claimed else "missing_evidence"), ra, rc


def decide(results: list[dict[str, Any]]) -> str:
    blocking = [r for r in results if r["severity"] == "blocking"]
    if any(r["status"] in BLOCKING_FAIL for r in blocking):
        return "不得作业"
    if any(r["status"] in BLOCKING_OPEN for r in blocking):
        return "需补证"
    if any(r["status"] == "needs_onsite" for r in blocking) and not any(r["status"] == "satisfied" for r in blocking):
        return "无法判断"
    if not any(r["status"] in {"satisfied", "violated", "conflict"} for r in results):
        return "无法判断"
    return "可作业"


def check_job(store: Store, job_id: str, *, only: set[str] | None = None, version: int | None = None,
              persist: bool = True) -> dict[str, Any]:
    """核查一次作业。only 给定时只重算这些义务（选择性重算用）；其余沿用已有结论。"""
    job = store.get_job(job_id)
    if job is None:
        raise KeyError(job_id)
    kg_version = version if version is not None else store.current_version()
    ctx = job["facts"].get("job", {})
    date = _get(job["facts"], "job.date")
    docs = applicable_docs(store, {k: _get(ctx, k) for k in ctx}, date, version)
    tables, th_index = tables_on(store, date, version)
    derive = [r for p in docs.values() for r in (p.get("derive") or [])]
    facts = prepare_facts(job["facts"], derive, tables)
    ev = Evaluator(facts, tables)

    obligations = store.nodes("Obligation", version=version, status="confirmed")
    eligible = [o for o in obligations if o.props.get("doc") in docs and valid_on(o.valid_from, o.valid_to, date)]
    valid_now = {o.node_id for o in eligible}
    if persist:
        _retire_except(store, job_id, valid_now)
    results: list[dict[str, Any]] = []
    for ob in eligible:
        if only is not None and ob.node_id not in only:
            continue
        status, ra, rc = evaluate_obligation(ob.props, ev)
        used = (ra.used if ra else set()) | (rc.used if rc else set())
        missing = (ra.missing if ra else set()) | (rc.missing if rc else set())
        anchors = (ra.anchors if ra else set()) | (rc.anchors if rc else set())
        limits = (ra.limits if ra else set()) | (rc.limits if rc else set())
        clause_node = f"{ob.props['doc']}#{ob.props['clause']}"
        deps: list[tuple[str, str, int | None]] = [("node", ob.node_id, ob.rev), ("node", clause_node, None)]
        deps += [("node", th_index[k], None) for k in sorted(limits) if k in th_index]
        deps += [("fact", p, None) for p in sorted(used | missing)]
        row = {
            "obligation": ob.node_id, "clause": clause_node, "status": status,
            "severity": ob.props["severity"], "element": ob.props["element"], "phase": ob.props["phase"],
            "summary": ob.props["summary"], "verify": ob.props["verify"], "kind": ob.props.get("kind") or "norm",
            "used": sorted(used), "missing": sorted(missing), "anchors": sorted(anchors),
            "thresholds": sorted(th_index[k] for k in limits if k in th_index),
        }
        results.append(row)
        if persist:
            seq = store.db.execute("SELECT COUNT(*) FROM conclusions WHERE job_id = ? AND subject = ?",
                                   [job_id, ob.node_id]).fetchone()[0]
            store.put_conclusion(f"{job_id}::{ob.node_id}::{seq + 1}", job_id, ob.node_id, status, row, deps, kg_version)

    if only is not None:  # 选择性重算：把没重算的结论并回来再汇总
        fresh = {r["obligation"] for r in results}
        for c in store.conclusions(job_id):
            if c["subject"] in valid_now and c["subject"] not in fresh and c["subject"] != "DECISION":
                results.append(c["detail"])
    decision = decide(results)
    documents = store.nodes("Document", version=version)
    note = coverage_note(date, _get(ctx, "industry"), documents, {o.props["doc"] for o in obligations},
                         results, decision)
    out = {"note": note, "job_id": job_id, "date": date, "kg_version": kg_version, "decision": decision,
           "documents": sorted(docs), "results": sorted(results, key=lambda r: r["obligation"])}
    if persist:
        seq = store.db.execute("SELECT COUNT(*) FROM conclusions WHERE job_id = ? AND subject = 'DECISION'",
                               [job_id]).fetchone()[0]
        store.put_conclusion(f"{job_id}::DECISION::{seq + 1}", job_id, "DECISION", decision,
                             {"counts": _counts(results), "note": note, "documents": sorted(docs)},
                             [("fact", "job.date", None), ("fact", "job.industry", None)]
                             + [("node", d.node_id, d.rev) for d in documents]
                             + [("node", r["obligation"], None) for r in results], kg_version)
        store.db.commit()
    return out


def _counts(results: list[dict[str, Any]]) -> dict[str, int]:
    c: dict[str, int] = {}
    for r in results:
        c[r["status"]] = c.get(r["status"], 0) + 1
    return c


def _retire_except(store: Store, job_id: str, valid_now: set[str]) -> list[str]:
    """把不在本次文件范围或有效期内的旧结论标为失效，与新结论一起提交。"""
    gone = []
    for c in store.conclusions(job_id):
        if c["subject"] != "DECISION" and c["subject"] not in valid_now:
            store.db.execute("UPDATE conclusions SET superseded_by = 'RETIRED' WHERE conclusion_id = ?", [c["conclusion_id"]])
            gone.append(c["subject"])
    return gone


def retire_stale(store: Store, job_id: str, version: int | None = None) -> list[str]:
    """单独清理过期或已不适用于该作业的结论，并提交。"""
    job = store.get_job(job_id)
    facts = job["facts"] if job else {}
    date = _get(facts, "job.date")
    docs = applicable_docs(store, {"industry": _get(facts, "job.industry")}, date, version)
    eligible = {o.node_id for o in store.nodes("Obligation", version=version, status="confirmed", on_date=date)
                if o.props.get("doc") in docs}
    gone = _retire_except(store, job_id, eligible)
    store.db.commit()
    return gone
