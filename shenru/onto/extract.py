"""结构优先的候选义务抽取。输入只有条款、受控词表与事实字段规范。"""
from __future__ import annotations

import argparse
import copy
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

from ..assets.normparse import Clause, normalize_pdf_text, parse_gb, parse_statute
from ..llm.client import LLMClient
from .expr_suggest import suggest_expressions

DEONTIC = re.compile(r"不得|不应|严禁|禁止|不准|应当|必须|方可|应(?!急|用|变|答)")
NEGATIVE = re.compile(r"不得|不应|严禁|禁止|不准")
FIELDS = ("subject", "modality", "element", "summary", "condition", "verify", "severity")
COMPARE_FIELDS = ("modality", "element", "subject")


def ancestors(clause: Clause, index: dict[str, Clause]) -> list[Clause]:
    out = []
    while clause.parent and clause.parent in index:
        clause = index[clause.parent]
        out.append(clause)
    return out


def exclusion_reason(clause: Clause, index: dict[str, Clause]) -> str | None:
    """排除结构性内容，以及罚则、日期和监管部门职责。"""
    chain = [clause, *ancestors(clause, index)]
    if any(c.kind == "appendix" for c in chain):
        return "附录"
    titles = " ".join(c.title or "" for c in chain)
    if re.search(r"范围|规范性引用|引用文件|术语|定义|证实方法|法律责任|罚则", titles):
        return "非义务章节"
    for c in chain:
        text = c.text
        if re.search(r"有下列行为之一[\s\S]*?(?:处|罚款)|处[\s\S]{0,50}罚款", text):
            return "罚则"
        if re.search(r"(?:本规定|本办法|本标准|本文件).*自.*(?:施行|实施)", text):
            return "施行日期"
        if re.match(r"(?:各级|县级以上|地方各级|县级以上地方各级)?(?:人民政府)?(?:应急管理|安全生产监督管理|监管|执法)部门", text):
            return "监管部门职责"
    return None


def identify(clauses: list[Clause]) -> list[dict[str, Any]]:
    """规范性识别；独立要求拆项，枚举内容清单归入父条款。"""
    index = {c.no: c for c in clauses}
    consumed: set[str] = set()
    units: list[dict[str, Any]] = []

    def descendants(c: Clause) -> list[Clause]:
        return [x for no in c.children if no in index
                for x in [index[no], *descendants(index[no])]]

    for c in clauses:
        if c.no in consumed or c.kind == "article" or exclusion_reason(c, index):
            continue
        children = [index[n] for n in c.children if n in index and index[n].kind == "item"]
        text = c.text.strip()
        if children:
            complete = all(DEONTIC.search(ch.text) for ch in children)
            if text.endswith(("：", ":")) and complete:
                continue
            if DEONTIC.search(text):
                sub = descendants(c)
                text += "\n" + "\n".join(ch.text for ch in sub)
                consumed.update(ch.no for ch in sub)
            else:
                continue
        if not DEONTIC.search(text):
            continue
        chain = ancestors(c, index)
        units.append({"clause": c.no, "text": text, "kind": c.kind,
                      "parent_titles": [p.title for p in reversed(chain) if p.title] + ([c.title] if c.title else []),
                      "parent_texts": [p.text for p in chain if p.text and p.kind != "article"],
                      "source_clauses": [c.no, *[s.no for s in descendants(c) if s.no in consumed]]})
    return units


def normalize_subject(subject: str | None, ontology: dict[str, Any]) -> str:
    for role in ontology["roles"]:
        if subject in [role["name"], *role.get("aliases", [])]:
            return role["name"]
    return subject or ""


def subject_in(text: str, ontology: dict[str, Any]) -> str | None:
    """只取要求谓语之前的主语，避免把宾语中的人员误认成主体。"""
    match = DEONTIC.search(text)
    prefix = text[:match.start()] if match else text[:40]
    hits = []
    for role in ontology["roles"]:
        for alias in [role["name"], *role.get("aliases", [])]:
            pos = prefix.find(alias)
            if pos >= 0:
                hits.append((pos, -len(alias), role["name"]))
    return min(hits)[2] if hits else None


def element_in(unit: dict[str, Any], ontology: dict[str, Any]) -> str:
    elements = ontology["control_elements"]
    for title in reversed(unit["parent_titles"]):
        exact = next((e["name"] for e in elements if e["name"] in title), None)
        if exact:
            return exact
        scores = [(sum(len(k) for k in e["keywords"] if k in title), e["name"]) for e in elements]
        best = max(scores, key=lambda p: p[0])
        if best[0]:
            return best[1]
    scores = [(sum(unit["text"].count(k) * len(k) for k in e["keywords"]), e["name"]) for e in elements]
    score, name = max(scores, key=lambda p: p[0])
    return name if score else ""


def phase_in(unit: dict[str, Any]) -> str:
    titles = " ".join(unit["parent_titles"])
    for word, phase in (("作业前", "作业前"), ("作业中", "作业中"), ("作业过程", "作业中"),
                        ("作业后", "作业后"), ("安全管理", "日常管理")):
        if word in titles:
            return phase
    text = unit["text"]
    if re.search(r"完工|作业结束|验收", text):
        return "作业后"
    if re.search(r"作业过程|作业期间|撤离|施救|中断", text):
        return "作业中"
    if re.search(r"作业前|进入前|方可|未经.*批准", text):
        return "作业前"
    return "日常管理"


def thresholds(text: str) -> list[dict[str, Any]]:
    """保留单位、比较词及原文；仅为候选，绝不直接作为已确认阈值。"""
    comparisons = {"不小于": ">=", "不少于": ">=", "至少": ">=", "大于等于": ">=",
                   "不大于": "<=", "不超过": "<=", "最多": "<=", "不得超过": "<=",
                   "小于等于": "<=", "大于": ">", "超过": ">", "小于": "<", "低于": "<"}
    units = r"%\s*(?:VOL|LEL)?|％|mg/m[³3]|ppm|分钟|min|小时|h|年|月|天|次|米|m|伏|V|人|台|套"
    pattern = re.compile(r"(" + "|".join(sorted(comparisons, key=len, reverse=True)) + r")\s*(\d+(?:\.\d+)?)\s*(" + units + r")", re.I)
    out = [{"type": "Threshold", "value": float(m[2]), "unit": m[3].strip(),
            "operator": comparisons[m[1]], "quote": m[0], "status": "candidate"} for m in pattern.finditer(text)]
    ranges = re.compile(r"(\d+(?:\.\d+)?)\s*(%|％)?\s*[～~—–-]\s*(\d+(?:\.\d+)?)\s*(" + units + r")", re.I)
    for m in ranges.finditer(text):
        out += [{"type": "Threshold", "value": float(m[i]), "unit": m[4].strip(),
                 "operator": op, "quote": m[0], "status": "candidate"} for i, op in ((1, ">="), (3, "<="))]
    return out


def extract_rule(unit: dict[str, Any], ontology: dict[str, Any], *, default_subject: str = "作业单位") -> dict[str, Any]:
    text = unit["text"]
    subject = next((s for t in [text, *unit["parent_texts"]] if (s := subject_in(t, ontology))), default_subject)
    records = [r["name"] for r in ontology["record_types"]
               if r["name"] in text or (r.get("form") and r["form"] in re.sub(r"\s", "", text))]
    documentary = bool(records or re.search(r"记录|台账|档案|制度|培训|审批|签字|协议|方案|归档", text))
    physical = bool(re.search(r"现场|佩戴|配备|通风|检测|设置|隔离|撤离|监护|防爆|照明", text))
    verify = "both" if documentary and physical else "document" if documentary else "onsite"
    phase = phase_in(unit)
    severity = "major"
    if re.search(r"记录|归档|保存|台账.*包括", text):
        severity = "minor"
    if re.search(r"方可|不得.*(?:进入|作业)|严禁|禁止.*(?:进入|作业)", text):
        severity = "blocking"
    condition = re.match(r"(.{1,100}?(?:时|的))，(?:应|不|必须)", text)
    return {"subject": subject, "modality": "MUST_NOT" if NEGATIVE.search(text) else "MUST",
            "element": element_in(unit, ontology), "phase": phase, "summary": text.replace("\n", "")[:40],
            "condition": condition[1] if condition else "", "verify": verify, "severity": severity,
            "thresholds": thresholds(text), "record_types": records}


# 唯一少样本来源：DB11/T 852—2019；原文逐段人工选取，不来自评测文件。
FEW_SHOTS = [
    ("5.1.2", "作业单位应按照有限空间作业方案，明确作业负责人、监护者、作业者及其安全职责。",
     {"subject": "作业单位", "modality": "MUST", "element": "管理制度", "summary": "按照作业方案明确相关人员及其安全职责", "condition": "", "verify": "document", "severity": "major"}),
    ("5.2.1", "有限空间作业前，应进行作业审批。有限空间作业审批表应经单位审批责任人签字确认，并存档保存至少1 年。",
     {"subject": "作业单位", "modality": "MUST", "element": "作业审批", "summary": "作业前审批并签字，审批表保存至少一年", "condition": "有限空间作业前", "verify": "document", "severity": "blocking"}),
    ("5.3", "有限空间作业前，作业负责人应对实施作业的全体人员进行安全交底，告知作业内容、作业方案、作业现场可能存在的危险有害因素、作业安全要求及应急处置措施等，并履行签字确认手续。",
     {"subject": "作业负责人", "modality": "MUST", "element": "安全交底", "summary": "作业前对全体人员交底并签字确认", "condition": "有限空间作业前", "verify": "document", "severity": "blocking"}),
    ("5.9.2.10", "气体检测结果应如实记录，内容应包括检测位置、检测时间、气体种类和浓度等信息。检测记录经检测人员签字后归档保存。气体检测记录表参见附录G。",
     {"subject": "检测人员", "modality": "MUST", "element": "气体检测", "summary": "如实记录检测信息，检测人员签字后归档", "condition": "", "verify": "document", "severity": "minor"}),
    ("5.11.2", "应向有限空间输送清洁空气，不应使用纯氧进行通风。",
     {"subject": "作业单位", "modality": "MUST_NOT", "element": "通风", "summary": "输送清洁空气，禁止用纯氧通风", "condition": "", "verify": "onsite", "severity": "blocking"}),
]


def output_schema(ontology: dict[str, Any]) -> dict[str, Any]:
    props = {f: {"type": "string"} for f in FIELDS}
    for key, values in {"subject": [r["name"] for r in ontology["roles"]],
                        "element": [e["name"] for e in ontology["control_elements"]],
                        "modality": ["MUST", "MUST_NOT"], "verify": ["document", "onsite", "both"],
                        "severity": ["blocking", "major", "minor"]}.items():
        props[key]["enum"] = values
    props["summary"]["maxLength"] = 40
    return {"type": "object", "properties": props, "required": list(FIELDS), "additionalProperties": False}


def extract_llm(client: Any, unit: dict[str, Any], ontology: dict[str, Any], *,
                default_subject: str = "作业单位", reverse: bool = False) -> dict[str, Any]:
    system = ("从规范条款抽取候选义务，只输出给定结构的 JSON。不得补写原文没有的要求。"
              "subject 从主体清单选择；无明确主体沿用上级或文件默认主体。modality=MUST 或 MUST_NOT。"
              "element 只能从环节清单选。summary 为40字以内一句话。condition 是自然语言适用条件，无则空字符串。"
              "verify=document查材料/onsite现场确认/both两者。severity：不满足就不能进入作业为 blocking；"
              "需要整改为 major；记录性要求为 minor。混合要求优先表达禁止性要求。")
    context = {"上级标题": unit["parent_titles"], "上级要求": unit["parent_texts"],
               "文件默认主体": default_subject, "环节清单": [e["name"] for e in ontology["control_elements"]],
               "主体清单": [r["name"] for r in ontology["roles"]]}
    examples = [{"来源": f"DB11/T 852—2019 {no}", "原文": t, "输出": a} for no, t, a in FEW_SHOTS]
    parts = ["参考示例：" + json.dumps(examples, ensure_ascii=False),
             "上下文：" + json.dumps(context, ensure_ascii=False), "待抽取原文：" + unit["text"]]
    if reverse:
        parts.reverse()
    result = client.chat_json([{"role": "system", "content": system},
                               {"role": "user", "content": "\n\n".join(parts)}],
                              json_schema=output_schema(ontology), max_tokens=512)
    schema = output_schema(ontology)
    for field in FIELDS:
        value = result.get(field)
        if not isinstance(value, str) or ("enum" in schema["properties"][field] and value not in schema["properties"][field]["enum"]):
            raise ValueError(f"模型字段不符合约束：{field}={value!r}")
    if len(result["summary"]) > 40:
        raise ValueError("模型摘要超过40字")
    return {f: result[f] for f in FIELDS}


def reconcile(rule: dict[str, Any], llm: dict[str, Any], repeat: dict[str, Any],
              ontology: dict[str, Any]) -> dict[str, Any]:
    disagreements, matches = [], 0
    for field in COMPARE_FIELDS:
        left, right = rule.get(field), llm.get(field)
        normalize = lambda v: normalize_subject(v, ontology) if field == "subject" else v
        if left and right and normalize(left) == normalize(right):
            matches += 1
        else:
            disagreements.append({"source": "rule_vs_llm", "field": field, "rule": left, "llm": right})
    for field in ("element", "modality"):
        if llm.get(field) and llm.get(field) == repeat.get(field):
            matches += 1
        else:
            disagreements.append({"source": "self_consistency", "field": field,
                                  "llm": llm.get(field), "repeat": repeat.get(field)})
    return {"confidence": matches / 5, "queue": "batch" if matches == 5 else "review",
            "disagreements": disagreements}


def extract_candidate(unit: dict[str, Any], ontology: dict[str, Any], *, doc: str,
                      client: Any | None = None, default_subject: str = "作业单位",
                      expressions: bool = False, fact_schema: dict | None = None) -> dict[str, Any]:
    rule = extract_rule(unit, ontology, default_subject=default_subject)
    llm, repeat, errors = {}, {}, []
    if client is not None:
        for reverse in (False, True):
            try:
                answer = extract_llm(client, unit, ontology, default_subject=default_subject, reverse=reverse)
                if reverse:
                    repeat = answer
                else:
                    llm = answer
            except (ValueError, RuntimeError, OSError, KeyError) as exc:
                errors.append(f"{'换序' if reverse else '首次'}抽取失败：{exc}")
    row = {**unit, **rule, **llm, "id": f"OB.{doc}.{unit['clause']}", "doc": doc,
           "applies_when": None, "check": None, "claim": None, "kind": "norm", "penalty": None,
           "status": "candidate", "origin": "rule+llm" if client else "rule",
           "rule": rule, "llm": llm, "llm_repeat": repeat, "errors": errors,
           **reconcile(rule, llm, repeat, ontology)}
    if expressions and client is not None:
        if fact_schema is None:
            raise ValueError("表达式建议需要事实字段规范")
        try:
            suggestion = suggest_expressions(client, row, fact_schema)
        except (ValueError, RuntimeError, OSError, KeyError) as exc:
            suggestion = {"applies_when": None, "check": None, "attempts": [], "errors": [str(exc)], "skipped": False}
        row["expression"] = suggestion
        row.update({k: suggestion[k] for k in ("applies_when", "check")})
    return row


def extract(clauses: list[Clause], ontology: dict[str, Any], **kwargs: Any) -> list[dict[str, Any]]:
    return [extract_candidate(unit, ontology, **kwargs) for unit in identify(clauses)]


def apply_review(candidates: list[dict[str, Any]], decisions: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """决策以候选 id 为键；缺失决策保持待审，不流入最终义务清单。"""
    ids = {c["id"] for c in candidates}
    if set(decisions) - ids:
        raise ValueError("审阅决策引用了不存在的候选")
    final, changes = [], []
    stats: dict[str, Any] = {"queues": dict(Counter(c["queue"] for c in candidates)),
                             "accepted_unchanged": 0, "edited": 0, "rejected": 0, "pending": 0}
    allowed = {*FIELDS, "phase", "applies_when", "check", "claim", "penalty", "record_types", "thresholds"}
    for c in candidates:
        decision = decisions.get(c["id"])
        if decision is None:
            stats["pending"] += 1
            continue
        if isinstance(decision, str):
            decision = {"action": decision}
        action = decision["action"]
        if action == "reject":
            stats["rejected"] += 1
            continue
        if action not in {"accept", "edit"}:
            raise ValueError(f"未知审阅动作：{action}")
        row = copy.deepcopy(c)
        if action == "edit":
            edits = decision.get("fields", {})
            if not edits or set(edits) - allowed:
                raise ValueError("edit 需要非空且受支持的 fields")
            changed = {k: {"before": c.get(k), "after": v} for k, v in edits.items() if c.get(k) != v}
            row.update(edits)
            changes.append({"id": c["id"], "fields": changed})
            stats["edited"] += 1
        else:
            stats["accepted_unchanged"] += 1
        row.update(status="confirmed", origin="human")
        final.append(row)
    stats["changes"] = changes
    stats["changed_fields"] = dict(Counter(k for ch in changes for k in ch["fields"]))
    return final, stats


def to_change_set(candidates: list[dict[str, Any]], *, valid_from: str | None = None,
                  valid_to: str | None = None) -> list[dict[str, Any]]:
    """返回既有变更集支持的操作；所有新增节点保持 candidate，绝不自动确认。"""
    ops, seen = [], set()
    for c in candidates:
        common = {"status": "candidate", "origin": c["origin"], "valid_from": valid_from, "valid_to": valid_to}
        anchor = f"{c['doc']}#{c['clause']}"
        ops.append({"op": "upsert_node", "node": {"node_id": c["id"], "type": "Obligation",
                    "label": c["summary"], "props": copy.deepcopy(c), **common},
                    "anchors": [{"anchor_id": anchor, "quote": c["text"]}]})
        targets = [("stated_in", anchor, None, {}), ("about", f"CE.{c['element']}", "ControlElement", {}),
                   ("binds", f"ROLE.{c['subject']}", "Role", {})]
        targets += [("requires_record", f"RT.{r}", "RecordType", {}) for r in c["record_types"]]
        targets += [("has_threshold", f"TH.{c['id']}.{i}", "Threshold", th | {"doc": c["doc"]})
                    for i, th in enumerate(c["thresholds"])]
        for relation, target, typ, props in targets:
            if target.endswith("."):
                continue
            if typ and target not in seen:
                ops.append({"op": "upsert_node", "node": {"node_id": target, "type": typ,
                            "label": target.split(".", 1)[1], "props": props, **common}})
                seen.add(target)
            ops.append({"op": "upsert_edge", "edge": {"src": c["id"], "rel": relation, "dst": target, **common}})
    return ops


def main() -> None:
    ap = argparse.ArgumentParser(description="从条款生成待人工确认的候选义务")
    ap.add_argument("--text", required=True)
    ap.add_argument("--doc", required=True)
    ap.add_argument("--parser", choices=["gb", "statute"], default="gb")
    ap.add_argument("--running-head")
    ap.add_argument("--ontology", default="data/seed/ontology.yaml")
    ap.add_argument("--schema", default="data/seed/job_facts.schema.yaml")
    ap.add_argument("--default-subject", default="作业单位")
    ap.add_argument("--rules-only", action="store_true")
    ap.add_argument("--expressions", action="store_true")
    ap.add_argument("--output", required=True)
    args = ap.parse_args()
    raw = Path(args.text).read_text(encoding="utf-8-sig")
    clauses = (parse_gb(normalize_pdf_text(raw, args.running_head), args.doc) if args.parser == "gb"
               else parse_statute(raw, args.doc))
    client = None if args.rules_only else LLMClient()
    if client is not None and (not client.base_url or not client.model):
        ap.error("未配置模型：请设置 SHENRU_LLM_BASE_URL / SHENRU_LLM_MODEL，或使用 --rules-only")
    ontology = yaml.safe_load(Path(args.ontology).read_text(encoding="utf-8"))
    schema = yaml.safe_load(Path(args.schema).read_text(encoding="utf-8")) if args.expressions else None
    candidates = extract(clauses, ontology, doc=args.doc, client=client, default_subject=args.default_subject,
                         expressions=args.expressions, fact_schema=schema)
    Path(args.output).write_text(yaml.safe_dump({"doc": args.doc, "obligations": candidates}, allow_unicode=True,
                                               sort_keys=False), encoding="utf-8")
    print(f"已生成 {len(candidates)} 条候选：{args.output}")


if __name__ == "__main__":
    main()
