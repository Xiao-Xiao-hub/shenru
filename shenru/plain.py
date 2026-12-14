"""把核查明细写成人能直接读的话，并拼出一份答复草稿。

`Service._finding` 的输出是给程序和查看端用的：事实是“路径 → 值”，缺的材料是字段路径。
本地 8–9B 模型直接读这种结构容易看错（实测把“一氧化碳 1 ppm”说成超限、把字段路径当成材料名）。
这里用查看端同一套中文字段名（`web/labels.py`）把每条问题写成句子，超过限值的读数直接标出来，
再按“结论 → 否决项 → 整改项 → 需现场确认 → 提醒”拼成草稿。草稿里的每个字都来自核查结果，不经过模型。
"""
from __future__ import annotations

from typing import Any

from .reason.check import assess_gas_reading, default_gas_bounds
from .web import labels as L

_GAS_KEY = {"硫化氢": "H2S", "一氧化碳": "CO"}
PROBLEM = ("不满足", "材料矛盾", "缺证据", "声明无佐证", "需人工核验", "适用性待确认")
REMINDER = "这是依据材料作出的核查结果；现场进入许可、气体环境判断和应急指挥仍由作业负责人和监护人负责。"


def _limits(f: dict[str, Any], store: Any) -> dict[str, tuple[float, str]]:
    """这条要求用到的限值：{"H2S": (7, "ppm")}。"""
    out = {}
    for t in f.get("用到的阈值", []):
        n = store.get_node(t["编号"])
        if n is None or not isinstance(t.get("值"), (int, float)):
            continue
        unit = L.THRESHOLD_UNITS.get(n.props.get("table"), "")
        key = _GAS_KEY.get(n.props.get("key"))
        if key and unit == "ppm":
            out[key] = (t["值"], unit)
    return out


def _gas_bounds(f: dict[str, Any], store: Any, limits: dict[str, tuple[float, str]]) -> dict[str, tuple[float | None, float | None, str]]:
    bounds = default_gas_bounds(store)
    for k, (val, unit) in limits.items():
        bounds[k] = (None, val, unit)
    return bounds


def _seen(f: dict[str, Any], limits: dict[str, tuple[float, str]], store: Any = None) -> list[str]:
    """材料里核对到的事实，一条一句；气体读数逐点逐气体标出合格、超限或缺证，不再把未标点笼统称为未超过限值。"""
    facts = {p: v for p, v in (f.get("核对到的事实") or {}).items() if not isinstance(L.show(v), str) or not L.show(v).startswith("共 ")}
    for mp in f.get("缺少的材料或字段") or []:
        if mp.startswith("gas.") and "[" in mp and mp not in facts:
            facts[mp] = None
    view = L.fact_view(facts)
    bounds = _gas_bounds(f, store, limits)
    lines = [f"{s['材料']} · {s['字段']}：{s['值']}" for s in view["单项"]]
    for t in view["表格"]:
        is_gas_table = t["路径"].startswith("gas.") and t["路径"] != "gas.other_readings"
        keys = [c["键"].rsplit(".", 1)[-1] for c in t["列"]]
        for row in t["行"]:
            cells = []
            for col, key, val in zip(t["列"], keys, row["值"]):
                if is_gas_table and key in bounds:
                    _, tag = assess_gas_reading(key, val, bounds)
                    disp = val if val != "" else "未填写"
                    cells.append(f"{col['名称']} {disp}{tag}")
                    continue
                if val == "":
                    continue
                cells.append(f"{col['名称']} {val}")
            if cells:
                lines.append(f"{t['名称']}第 {row['序号']} 条：" + "，".join(cells))
    return lines


def finding(f: dict[str, Any], store: Any) -> dict[str, Any]:
    """一条核查明细的人读版本。"""
    limits = _limits(f, store)
    clause = f["条款"]
    asset = store.get_asset(clause["锚点"].split("#")[0]) or {}
    out: dict[str, Any] = {
        "环节": f["环节"], "等级": f["等级"], "结果": f"{f['结果']}（{L.STATUS_NOTES.get(f['结果'], '')}）",
        "要求": f["要求"], "条款": f"《{asset.get('title', clause['锚点'].split('#')[0])}》{clause.get('名称') or ''}",
        "条款原文": clause.get("原文"), "锚点": clause["锚点"],
    }
    if f.get("说明"):
        out["说明"] = f["说明"]
    seen = _seen(f, limits, store)
    if seen:
        out["材料里看到的"] = seen
    if f.get("缺少的材料或字段"):
        out["缺少的材料"] = [L.field_text(p) for p in f["缺少的材料或字段"]]
    if limits:
        names = {v: k for k, v in _GAS_KEY.items()}
        out["限值"] = [f"{names[k]} {v[0]:g} {v[1]}" for k, v in limits.items()]
    sim = (f.get("相似事故") or [])[:1]
    if sim:
        s = sim[0]
        text = (s.get("调查认定") or "")[:90]
        out["相似事故"] = (f"{s['名称']}（{s.get('日期') or '日期不详'}，{s.get('空间类型') or '空间类型不详'}"
                        + (f"，死亡 {s['死亡']} 人" if s.get("死亡") else "") + f"）调查认定：“{text}”"
                        + ("（机器从报告里摘出，待人工确认；只作警示，不是法规要求）" if s.get("状态") == "待确认" else ""))
    out["义务编号"] = f["义务"]
    return out


def _line(i: int, p: dict[str, Any]) -> str:
    s = f"{i}. {p['环节']}｜{p['结果'].split('（')[0]}：要求“{p['要求']}”（{p['条款']}）。"
    if p.get("材料里看到的"):
        items = p["材料里看到的"]
        flagged = [x for x in items if any(w in x for w in ("超过限值", "超限", "缺证"))]
        picked = flagged + [x for x in items if x not in flagged]
        ordered = [x for x in items if x in set(picked[:6])]
        s += "材料里看到：" + "；".join(ordered) + "。"
    if p.get("缺少的材料"):
        s += "缺少：" + "；".join(p["缺少的材料"][:5]) + "。"
    return s


def report(raw: dict[str, Any], store: Any) -> dict[str, Any]:
    """把 job_check 的原始结果改写成人读版本，并附答复草稿。"""
    rows = raw["明细"]
    plain = [finding(f, store) for f in rows if f["结果"] != "需现场确认" and f["结果"] in PROBLEM + ("满足", "不适用")]
    onsite = [{"环节": f["环节"], "要求": f["要求"], "锚点": f["条款"]["锚点"]} for f in rows if f["结果"] == "需现场确认"]
    veto = [p for p in plain if p["等级"] == "否决项" and p["结果"].split("（")[0] in PROBLEM]
    fix = [p for p in plain if p["等级"] != "否决项" and p["结果"].split("（")[0] in PROBLEM]
    counts = "，".join(f"{k} {v}" for k, v in raw["统计"].items())
    draft = [f"结论：{raw['结论']}。{L.VERDICT_NOTES.get(raw['结论'], '')}（作业 {raw['作业']}，作业日期 {raw['作业日期'] or '未提供'}；逐条核查统计：{counts or '0 条'}）"]
    if raw.get("说明"):
        draft.append(raw["说明"])
    if veto:
        draft.append(f"否决项问题 {len(veto)} 条：")
        draft += [_line(i, p) for i, p in enumerate(veto, 1)]
    if fix:
        draft.append(f"整改项问题 {len(fix)} 条（不影响能否作业的结论，但应当整改）：")
        draft += [_line(i, p) for i, p in enumerate(fix, 1)]
    if raw["结论"] == "可作业" and not veto and not fix:
        draft.append("已核对的材料项中未发现不满足或缺证据的问题。")
    if onsite:
        draft.append(f"另有 {len(onsite)} 项材料证明不了、需要到现场确认，例如：" + "；".join(o["要求"] for o in onsite[:3]) + "。")
    if raw.get("解析告警"):
        warns = [str(x.get("reason") or x) for x in raw["解析告警"]]
        draft.append(f"材料解析告警（共 {len(raw['解析告警'])} 项，须人工核对原件）：" + "；".join(warns[:5]) + "。")
    draft.append("提醒：" + REMINDER)
    out = {k: raw[k] for k in ("作业", "作业日期", "结论", "依据文件", "统计") if k in raw}
    if raw.get("说明"):
        out["说明"] = raw["说明"]
    if raw.get("解析告警"):
        out["解析告警"] = raw["解析告警"]
    out["答复草稿"] = "\n".join(draft)
    out["否决项问题"] = veto
    out["整改项问题"] = fix
    other = [p for p in plain if p not in veto and p not in fix]
    if other:
        out["其余项目"] = other
    if onsite:
        out["需现场确认"] = onsite
    if raw.get("查看链接"):
        out["查看链接"] = raw["查看链接"]
    return out


def violation(raw: dict[str, Any], svc: Any, facts: str) -> dict[str, Any]:
    """把违法认定的原始结果改写成人读版本：条款写出处，指出最相关的一项，罚则分主次，并附答复草稿。"""
    from .pack import Pack, _cut
    pk = Pack(svc)
    date = raw.get("行为日期")
    items, draft = [], []
    label = "检索采用日期" if raw.get("适用提示") else "行为日期"
    draft.append(f"认定（{label} {date}；只适用当时有效的规定）：")
    if raw.get("适用提示"):
        draft.append(raw["适用提示"])
    for i, x in enumerate(raw["认定"], 1):
        anchor = x["违反的条款"]["锚点"]
        doc = anchor.split("#")[0]
        clause = {"出处": pk._source(anchor), "锚点": anchor, "原文": x["违反的条款"]["原文"]}
        best = next((n for _, n in svc._rank(facts, date, ["Clause"]) if n.node_id.startswith(anchor + ".")), None)
        if best is not None and best.props.get("kind") == "item":
            clause["最相关的一项"] = {"出处": pk._source(best.node_id), "锚点": best.node_id, "原文": best.props.get("text")}
        main = [p for p in x["罚则"] if p["来源"] == "图谱中的罚则关系"] or [p for p in x["罚则"] if p["锚点"].split("#")[0] == doc]
        main = main[:1]
        if not main:        # 图谱关系和相似案例里都没有：在同一份文件里按文字找写着这种行为的罚则项
            for _, n in svc._rank(facts, date, ["Clause"]):
                art = pk._article_of(n.node_id)
                if (n.node_id.split("#")[0] == doc and not n.node_id.startswith(anchor) and n.props.get("kind") == "item"
                        and art is not None and "罚款" in (art.props.get("text") or "").split("\n")[0]):
                    main = [{"锚点": n.node_id, "整条原文": _cut(art.props.get("text"), 420), "来源": "按文字在同一份文件里匹配到的罚则（未经人工确认）"}]
                    break
        other = [pk._source(p["锚点"]) for p in x["罚则"] if p not in main]
        item: dict[str, Any] = {"违反的条款": clause, "管理环节": x["管理环节"], "把握": x["把握"]}
        line = f"{i}. 违反{clause['出处']}"
        if clause.get("最相关的一项"):
            line += f"，对应其中的{clause['最相关的一项']['出处'].replace(clause['出处'], '')}：“{clause['最相关的一项']['原文']}”。"
        else:
            line += f"：“{_cut(clause['原文'], 160, '…')}”。"
        if main:
            item["罚则"] = {"出处": pk._source(main[0]["锚点"]), "锚点": main[0]["锚点"], "整条原文": main[0]["整条原文"], "来源": main[0]["来源"]}
            line += f"\n   罚则：{item['罚则']['出处']}。原文：“{main[0]['整条原文']}”"
        else:
            line += "\n   罚则：图谱里没有找到与这一条直接对应的罚则，不要自行补金额。"
        if other:
            item["相似案例里还引用过的其他处罚依据（未必适用于本事实，不要当作本次的罚则）"] = other
        cases = x["相似案例"][:2]
        if cases:
            item["相似案例"] = [{"案例": c["案例"], "事实": _cut(c["事实"], 110, "…"), "说明": c["说明"]} for c in cases]
            line += f"\n   相似案例：{cases[0]['案例']}——{_cut(cases[0]['事实'], 90, '…')}"
        items.append(item)
        draft.append(line)
    if not items:
        draft.append("按现有知识库没有找到明确对应的条款；请补充具体事实（谁、在什么有限空间、做了什么或没做什么）。")
    draft.append("说明：这是依据条文和历史处罚案例给出的认定建议，处罚决定由执法机关作出。")
    return {"行为日期": date, "当时有效且适用的文件": raw["当时有效且适用的文件"], "答复草稿": "\n".join(draft), "认定": items,
            "说明": raw["说明"]}
