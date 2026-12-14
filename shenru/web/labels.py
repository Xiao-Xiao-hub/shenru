"""查看端的呈现用词表：把内部字段路径、状态码、属性键和核对表达式换成读者看得懂的中文。

只影响页面上的文字，不参与任何核查与认定。作业事实字段的含义以 data/seed/job_facts.schema.yaml 为准；
tests/test_web_labels.py 会核对那份规范里的每个字段、每条义务的核对规则都能在这里读成中文。
"""
from __future__ import annotations

import ast
import re
from typing import Any

# ───────────────────────── 图谱：类型、状态、关系、属性 ─────────────────────────
# 取值的中文：节点类型、状态、来源方式、关系、变更操作，以及几个枚举属性的取值。
LABELS = {
    # 节点类型
    "Document": "文件", "Clause": "条款", "Obligation": "义务", "Threshold": "阈值", "Term": "术语",
    "ControlElement": "管理环节", "Role": "责任主体", "SpaceType": "空间类型", "Hazard": "危险因素",
    "Gas": "气体", "Activity": "作业活动", "RecordType": "记录类型", "Industry": "行业",
    "Incident": "事故", "Finding": "调查认定", "PenaltyCase": "处罚案例", "ViolationPattern": "违法情形", "Lesson": "教训",
    # 状态与来源方式
    "candidate": "待确认", "confirmed": "已确认", "rejected": "已驳回", "pending": "待确认", "applied": "已应用",
    "needs_manual_review": "需人工核验",
    "rule": "规则解析", "human": "人工整理", "llm": "模型抽取", "rule+llm": "规则与模型", "extracted": "文书抽取",
    # 关系
    "part_of": "属于", "stated_in": "出自条款", "binds": "约束主体", "about": "管理环节",
    "has_threshold": "使用阈值", "requires_record": "要求记录", "penalized_by": "处罚依据", "defines": "定义",
    "has_finding": "调查认定", "violates": "违反", "cites_basis": "引用罚则", "occurred_in": "发生于",
    "involved": "涉及", "instance_of": "属于情形", "derived_from": "来自", "reinforces": "强化义务",
    "supersedes": "替代", "corresponds_to": "对应",
    # 变更操作
    "upsert_node": "新增或修改节点", "upsert_edge": "新增或修改关系",
    "remove_node": "移除节点", "remove_edge": "移除关系", "set_validity": "修改有效期",
    # 枚举属性的取值
    "blocking": "否决项", "major": "整改项", "minor": "记录项", "norm": "规范要求", "consistency": "跨材料一致性规则",
    "MUST": "必须做到", "MUST_NOT": "禁止", "MAY": "可以",
    "document": "查阅材料", "onsite": "现场确认", "both": "查阅材料并现场确认",
    "article": "条", "clause": "条款", "para": "款或段", "item": "项", "chapter": "章", "section": "节", "appendix": "附录", "field": "表单字段",
    "publish": "按发布日期", "decision": "按决定日期", "facts": "按事实中写明的日期",
    "gas_alarm_ppm": "附录 C 气体报警值（ppm）", "gas_alarm_mgm3": "附录 C 气体报警值（mg/m³）",
    "enterprise_alarm_ppm": "企业气体报警设定值（ppm）", "enterprise_alarm_mgm3": "企业气体报警设定值（mg/m³）",
}
# 属性键的中文。
KEYS = {
    "label": "名称", "type": "类型", "status": "状态", "origin": "来源方式", "confidence": "置信度",
    "valid_from": "生效日期", "valid_to": "失效日期", "props": "属性", "node_id": "节点编号", "edge_id": "关系编号",
    "form": "标准表单", "fact_section": "作业事实段落", "fact_paths": "对应的材料字段",
    "record": "指定的记录类型", "unmapped_record_fields": "尚未唯一对应记录的字段",
    "src": "起点", "dst": "终点", "rel": "关系",
    "value": "值", "enterprise_value": "企业报警设定值", "base_version": "提案基准版本", "base_rev": "提案基准修订号",
    "summary": "要求摘要", "text": "原文", "subject": "责任主体", "phase": "阶段", "element": "管理环节",
    "check": "核对规则", "claim": "表单上的声明项", "applies_when": "适用条件", "verify": "证实方法", "severity": "等级",
    "kind": "类别", "doc": "依据文件", "clause": "条款", "table": "阈值表", "key": "项目", "title": "标题",
    "facts": "事实", "date": "日期", "no": "条款编号", "modality": "要求性质", "penalty": "罚则条款",
    "aliases": "别称", "doc_no": "文号", "family": "所属文件", "short": "简称", "scope_industries": "只适用于的行业",
    "scope_excluded": "不适用的行业", "scope_members": "行业范围分项", "derive": "情境推导规则", "keywords": "关键词", "std": "标准依据",
    "typical_hazards": "典型危险因素", "cause_kind": "原因类别", "evidence": "归入各环节的依据",
    "amount_yuan": "罚款金额（元）", "date_source": "日期来源", "industry": "行业", "region": "地区",
    "unresolved": "未能对上的引用", "activity": "作业活动", "blind_rescue": "盲目施救", "deaths": "死亡人数",
    "injured": "受伤人数", "gas": "涉及气体", "hazard": "危险因素", "is_gongmao": "属于工贸行业",
    "report_kind": "报告类别", "space_raw": "报告中的空间名称", "space_type": "空间类型", "definition": "定义",
    "amended_by": "修改依据", "previous": "修改前的条文", "score": "相似度", "basis": "对齐依据", "quote": "引文",
    "support": "支持案例数", "exemplars": "示例", "GB": "GB 46768", "13": "13 号令",
    "set": "推出的情境", "when": "推出条件", "basis_anchor": "依据条款",
}
# 同一个键在不同类型的节点上含义不同的，按“类型.键”单独说明。
CONTEXT_KEYS = {
    "Clause.kind": "层级", "Finding.text": "认定原文", "PenaltyCase.facts": "违法事实", "PenaltyCase.penalty": "处罚内容",
    "PenaltyCase.date": "违法或处罚日期", "Incident.date": "事故日期", "Incident.severity": "事故等级",
}
THRESHOLD_UNITS = {"gas_alarm_ppm": "ppm", "gas_alarm_mgm3": "mg/m³",
                   "enterprise_alarm_ppm": "ppm", "enterprise_alarm_mgm3": "mg/m³"}
LIMIT_PHRASES = {"gas_alarm_ppm": "附录 C 的{key}报警值（ppm）", "gas_alarm_mgm3": "附录 C 的{key}报警值（mg/m³）",
                 "enterprise_alarm_ppm": "{key}的企业报警设定值（ppm）", "enterprise_alarm_mgm3": "{key}的企业报警设定值（mg/m³）"}

VERDICT_NOTES = {
    "不得作业": "有否决项的材料表明不满足要求，整改并重新核查前不得作业。",
    "需补证": "否决项没有发现不满足，但有否决项缺少证据，补齐材料后重新核查。",
    "可作业": "材料核查未见适用否决项不满足或缺证据，现场项仍须核验。",
    "无法判断": "现有依据不足以给出作业结论。",
    "尚未核查": "该作业还没有保存的核查结论。",
}
GROUP_NOTES = {
    "否决项问题": "否决项只要有一条不满足或材料矛盾，就不得作业；缺证据的需要补证。",
    "整改项问题": "不影响能否作业的结论，但应当整改。",
    "需现场确认": "这些要求材料证明不了，需要到现场核实。",
    "已满足": "材料能够证明已做到。",
    "不适用": "按本次作业的情境，这些要求不适用。",
}
STATUS_NOTES = {
    "满足": "材料能够证明已做到",
    "不满足": "材料表明没有做到",
    "材料矛盾": "表单上勾选了“已做到”，但其他材料表明没有做到",
    "缺证据": "缺少判断所需的材料或字段",
    "声明无佐证": "表单上勾选了“已做到”，但找不到支撑记录",
    "需人工核验": "已辨识但缺少逐气体实测浓度或标准限值核对依据，须由专业人员人工核验",
    "需现场确认": "材料证明不了，需要现场核实",
    "不适用": "本次作业不适用这条要求",
    "适用性待确认": "缺少判断是否适用所需的信息",
}


def cn(value: Any) -> str:
    """把一个类型、状态、关系或枚举取值换成中文；不认识的（包括数字和普通文字）原样返回。"""
    return LABELS.get(value, str(value)) if isinstance(value, str) else str(value)


def key_cn(key: Any, context: str | None = None) -> str:
    """把一个属性键换成中文；context 是所属的节点类型。"""
    return CONTEXT_KEYS.get(f"{context}.{key}") or KEYS.get(str(key), str(key))


# ───────────────────────── 作业事实：材料与字段 ─────────────────────────
SECTIONS = {
    "job": "作业情境", "ledger": "有限空间管理台账", "rules": "安全管理制度", "site": "现场勘察记录",
    "training": "安全培训记录", "equipment": "设备设施台账与检定记录", "emergency": "应急预案与演练记录",
    "contract": "发包作业材料", "risk": "风险评估记录", "permit": "作业审批表", "briefing": "安全交底记录",
    "isolation": "隔离措施记录", "cleaning": "清除置换记录", "ventilation": "通风记录", "ppe": "个体防护装备",
    "gas": "气体检测记录表", "entry": "进入确认表", "evacuation": "撤离记录", "completion": "完工验收表",
    "people": "本次作业相关人员",
}
# 材料锚点编号（<作业编号>.<材料>#<位置>）里“材料”一段的名称；与 SECTIONS 用词一致。
MATERIALS = SECTIONS

_GAS_ITEM = {"position": "检测位置", "time": "检测时间", "O2": "氧含量（%）", "LEL": "可燃气体（%LEL）",
             "H2S": "硫化氢（ppm）", "CO": "一氧化碳（ppm）", "verdict": "记录表上的判定"}
_GAS_LISTS = {"initial": "初始气体检测", "recheck": "作业前再次检测", "during": "作业中气体检测",
              "reentry": "中断后再次进入前的检测", "pre_entry": "进入前最后一次检测"}

FIELDS: dict[str, str] = {
    "job.date": "作业日期", "job.industry": "行业", "job.space_type": "有限空间类型", "job.activity": "作业内容",
    "job.outsourced": "发包给其他单位实施", "job.explosive_risk": "存在爆炸危险", "job.dust_explosive": "存在粉尘爆炸危险",
    "job.multi_space_site": "多个有限空间集中布置", "job.needs_isolation": "有需要隔离的物料、能量或设备设施",
    "job.residue_hazard": "盛装或残留物料可能危害作业", "job.residue": "仍有积水、积泥或残渣",
    "job.complex_gas": "气体环境复杂到需要委托检测", "job.orientation": "人员进入方向", "job.depth_m": "竖向深度（米）",
    "job.env": "环境特征", "job.gas_risk_during": "作业中可能缺氧或浓度突升", "job.interrupted": "作业中断过",
    "job.interrupted_at": "作业中断时间", "job.reentry_at": "中断后再次进入时间",
    "job.interruptions": "作业中断与再次进入记录", "job.interruptions.interrupted_at": "作业中断时间",
    "job.interruptions.reentry_at": "再次进入时间", "job.interruptions.ventilated": "再次进入前已重新通风",
    "job.completed": "作业已完工", "job.poison_risk": "存在中毒和窒息风险",
    "ledger.entries": "台账条目", "ledger.entries.name": "有限空间名称", "ledger.entries.location": "位置",
    "ledger.entries.hazards": "主要危险因素",
    "rules.operation": "作业单位的制度", "rules.operation.covers": "作业单位制度覆盖的内容",
    "rules.contractor": "发包单位的制度", "rules.contractor.covers": "发包单位制度覆盖的内容",
    "site.warning_sign": "出入口周边有明显的安全警示标志", "site.board": "设置了安全风险告知牌",
    "site.enclosed": "作业区域已封闭", "site.physical_barrier": "平时采取了上锁、隔离栏等物理隔离",
    "training.topics": "培训内容", "training.archive": "培训档案", "training.archive.sign_in": "签到表已归档",
    "training.archive.materials": "培训资料已归档", "training.records": "培训记录",
    "training.records.person": "姓名", "training.records.date": "培训日期", "training.records.passed": "考核合格",
    "equipment.ledger_exists": "建立了设备设施管理台账", "equipment.keeper": "设备设施管理负责人",
    "equipment.ppe_certified": "防护用品和救援装备符合标准", "equipment.pre_check": "作业前检查了设备的齐备性、安全性、完好性",
    "equipment.explosion_proof": "电气设备符合防爆要求", "equipment.lighting_voltage": "照明灯具额定电压（V）",
    "equipment.detector": "气体检测报警仪", "equipment.detector.gb12358": "检测报警仪符合 GB 12358",
    "equipment.detector.pump": "检测报警仪为泵吸式", "equipment.detector.calibrated_on": "检测报警仪最近一次检定或校准日期",
    "equipment.detector.alarm": "检测报警仪的报警设定值",
    "equipment.detector.alarm.O2_low": "检测报警仪的氧含量低限报警值（%）",
    "equipment.detector.alarm.O2_high": "检测报警仪的氧含量高限报警值（%）",
    "equipment.detector.alarm.LEL": "检测报警仪的可燃气体报警值（%LEL）",
    "equipment.detector.alarm.H2S": "检测报警仪的硫化氢报警值（ppm）",
    "equipment.detector.alarm.CO": "检测报警仪的一氧化碳报警值（ppm）",
    "equipment.cylinder": "呼吸器气瓶", "equipment.cylinder.valid_until": "呼吸器气瓶检验有效期",
    "emergency.plan": "应急预案", "emergency.plan.exists": "有应急预案", "emergency.plan.kind": "应急预案类型",
    "emergency.drills": "应急演练记录", "emergency.drills.date": "演练日期", "emergency.drills.kind": "演练类型",
    "emergency.drills.evaluated": "做了效果评估",
    "contract.review_record": "有对作业单位安全生产条件的审核记录", "contract.agreement": "安全生产管理协议",
    "contract.agreement.exists": "签订了安全生产管理协议", "contract.agreement.duties_normal": "协议明确了常态安全职责",
    "contract.agreement.duties_emergency": "协议明确了应急处置职责", "contract.site_inspection": "有发包单位现场安全检查记录",
    "risk.exists": "有风险评估记录", "risk.hazards": "辨识出的危险因素", "risk.measures": "防控措施",
    "risk.gases": "分析出的可能存在的气体", "risk.other_gases": "需要检测的其他气体",
    "risk.contractor_participated": "发包单位参与了风险评估",
    "permit.no": "审批表编号", "permit.space_name": "审批表上的有限空间名称", "permit.content": "作业内容",
    "permit.unit": "作业单位", "permit.contractor": "发包情况", "permit.contractor.involved": "涉及发包",
    "permit.contractor.name": "发包单位名称", "permit.supervisor": "作业负责人", "permit.attendant": "监护人",
    "permit.operators": "作业人", "permit.planned_start": "计划开始时间", "permit.planned_end": "计划结束时间",
    "permit.hazards": "可能存在的危险因素", "permit.measures": "主要安全防护措施勾选项",
    "permit.measures.risk_assessed": "勾选项：已做风险评估", "permit.measures.trained": "勾选项：已做安全培训",
    "permit.measures.equipped": "勾选项：已配备设备设施", "permit.measures.emergency_ready": "勾选项：已做应急准备",
    "permit.measures.other": "其他安全防护措施", "permit.supervisor_opinion": "作业负责人意见",
    "permit.supervisor_opinion.agree": "作业负责人同意", "permit.supervisor_opinion.signed": "作业负责人已签字",
    "permit.supervisor_opinion.time": "作业负责人签字时间", "permit.approver": "作业审批人",
    "permit.approver.name": "审批人姓名", "permit.approver.role": "审批人身份", "permit.approver.approved": "审批人已批准",
    "permit.approver.signed": "审批人已签字", "permit.approver.time": "审批时间",
    "permit.contractor_approver": "发包单位审批人", "permit.contractor_approver.name": "发包单位审批人姓名",
    "permit.contractor_approver.approved": "发包单位审批人已批准", "permit.contractor_approver.signed": "发包单位审批人已签字",
    "permit.contractor_approver.time": "发包单位审批时间",
    "briefing.exists": "有安全交底记录", "briefing.by": "交底人", "briefing.time": "交底时间",
    "briefing.attendees": "被交底人", "briefing.signed_all": "交底人和被交底人均已签字", "briefing.covers": "交底内容",
    "isolation.done": "已采取隔离措施", "isolation.lockout": "已上锁挂牌", "isolation.guarded": "已安排专人看管",
    "cleaning.done": "已清除置换",
    "ventilation.natural": "已自然通风", "ventilation.mechanical": "已机械通风", "ventilation.medium": "通风介质",
    "ventilation.continuous": "作业过程中持续通风", "ventilation.continuous_mechanical": "作业过程中持续机械通风",
    "ventilation.reentry": "中断后再次进入前已重新通风",
    "ventilation.cause_analyzed": "再次检测仍不合格时已分析原因并采取措施",
    "ppe.items": "作业人实际配备的防护装备",
    "gas.space_name": "检测记录表上的有限空间名称", "gas.inspector": "检测人员", "gas.inspector.name": "检测人员姓名",
    "gas.inspector.signed": "检测人员已签字", "gas.other_tested": "检测过的其他气体",
    "gas.other_readings": "其他有毒有害气体实测记录", "gas.other_readings.gas": "气体名称",
    "gas.other_readings.value": "实测浓度", "gas.other_readings.unit": "浓度单位",
    "gas.outsourced_test": "已委托检测",
    "entry.no": "进入确认表编号", "entry.actual_start": "实际进入时间", "entry.confirm": "进入确认项",
    "entry.confirm.briefed": "确认项：已安全交底", "entry.confirm.enclosed": "确认项：作业区域已封闭",
    "entry.confirm.equipment": "确认项：设备设施齐备完好", "entry.confirm.isolated": "确认项：已隔离",
    "entry.confirm.cleaned": "确认项：已清除置换", "entry.confirm.natural_vent": "确认项：已通风",
    "entry.confirm.gas_ok": "确认项：气体检测合格", "entry.confirm.ppe": "确认项：防护装备已穿戴",
    "entry.supervisor": "作业负责人确认", "entry.supervisor.agree": "作业负责人同意进入",
    "entry.supervisor.signed": "作业负责人已签字", "entry.supervisor.time": "作业负责人签字时间",
    "evacuation.recorded": "有撤离记录",
    "completion.no": "完工验收表编号", "completion.actual_end": "实际完工时间", "completion.check": "完工检查项",
    "completion.check.all_out": "人员已全部撤出", "completion.check.tools_out": "工具器材已清点带出",
    "completion.check.closed": "出入口已关闭", "completion.check.isolation_removed": "隔离措施已解除",
    "completion.supervisor": "作业负责人验收", "completion.supervisor.passed": "作业负责人验收通过",
    "completion.supervisor.signed": "作业负责人已签字",
    "people.operation": "作业单位人员", "people.operation.name": "姓名", "people.operation.role": "角色",
    "people.contractor": "发包单位人员", "people.contractor.name": "姓名", "people.contractor.role": "角色",
}
for _list, _name in _GAS_LISTS.items():
    FIELDS[f"gas.{_list}"] = _name
    for _key, _label in _GAS_ITEM.items():
        FIELDS[f"gas.{_list}.{_key}"] = _label
# 材料锚点位置里的简写（审批表上的一整栏）
ANCHOR_SPOTS = {"permit.approver": "作业审批人签字栏"}

_INDEX = re.compile(r"\[(\d+)\]")


_LISTS = {"ledger.entries", "training.records", "emergency.drills", "people.operation", "people.contractor",
          "gas.other_readings", "job.interruptions", *(f"gas.{k}" for k in _GAS_LISTS)}


def _list_prefix(plain: str) -> str | None:
    """路径所属的列表型记录（如某一次气体检测的各检测点）；不在列表里就返回 None。"""
    parts = plain.split(".")
    for i in range(len(parts), 1, -1):
        if ".".join(parts[:i]) in _LISTS:
            return ".".join(parts[:i])
    return None


def field(path: str) -> dict[str, Any]:
    """一个事实路径的读法：{"材料": 所在材料, "字段": 字段名, "行": 第几条（列表项才有）, "路径": 内部路径}。"""
    index = _INDEX.search(path)
    plain = _INDEX.sub("", path)
    section = plain.split(".", 1)[0]
    material = SECTIONS.get(section, section)
    row = int(index.group(1)) + 1 if index else None
    parent = _list_prefix(plain)
    if parent and plain != parent:
        name = f"{FIELDS[parent]}{f'第 {row} 条' if row else ''} · {FIELDS.get(plain, plain.rsplit('.', 1)[-1])}"
    else:
        name = FIELDS.get(plain, plain if "." not in plain else plain.split(".", 1)[1])
        if row:
            name += f"第 {row} 条"
    return {"材料": material, "字段": name, "行": row, "路径": path}


def field_text(path: str) -> str:
    f = field(path)
    return f"{f['材料']} · {f['字段']}"


def anchor_spot(anchor_id: str) -> dict[str, str] | None:
    """作业材料锚点（<作业编号>.<材料>#<位置>）的读法；不是这种写法的返回 None。"""
    asset, _, spot = anchor_id.partition("#")
    material = asset.rsplit(".", 1)[-1]
    if not spot or material not in MATERIALS:
        return None
    parts = spot.split(".")
    if len(parts) >= 2 and parts[1].isdigit():     # 位置里的行号从 1 起，事实路径里从 0 起
        path = f"{material}.{parts[0]}[{int(parts[1]) - 1}]" + "".join("." + p for p in parts[2:])
    else:
        path = f"{material}.{spot}"
    name = ANCHOR_SPOTS.get(_INDEX.sub("", path)) or field(path)["字段"]
    return {"材料": MATERIALS[material], "位置": name, "路径": path}


def show(value: Any) -> str:
    """把一个事实的值写成一句话里能读的样子。"""
    if value is None:
        return "未填写"
    if value is True:
        return "是"
    if value is False:
        return "否"
    if isinstance(value, dict) and "v" in value and set(value) <= {"v", "a", "c", "raw"}:
        return show(value["v"])
    if isinstance(value, (list, tuple)):
        if value and all(isinstance(v, dict) and "v" not in v for v in value):
            return f"共 {len(value)} 条记录"
        return "、".join(show(v) for v in value) if value else "（空）"
    if isinstance(value, dict):
        return "；".join(f"{FIELDS.get(k, k)}：{show(v)}" for k, v in value.items())
    return str(value)


def fact_view(facts: dict[str, Any]) -> dict[str, Any]:
    """把“路径 → 值”整理成页面好读的两部分：单项事实一行一条；列表型记录（如各检测点读数）拼成表格。"""
    singles: list[dict[str, Any]] = []
    tables: dict[str, dict[str, Any]] = {}
    for path, value in facts.items():
        plain = _INDEX.sub("", path)
        parent = _list_prefix(plain)
        index = _INDEX.search(path)
        if parent and index and plain != parent:
            t = tables.setdefault(parent, {"材料": SECTIONS.get(parent.split(".")[0], ""), "名称": FIELDS[parent],
                                           "路径": parent, "列": [], "行": {}})
            column = {"名称": FIELDS.get(plain, plain.rsplit(".", 1)[-1]), "键": plain}
            if column not in t["列"]:
                t["列"].append(column)
            t["行"].setdefault(int(index.group(1)) + 1, {})[plain] = show(value)
        else:
            singles.append(field(path) | {"值": "没有记录" if parent == plain and value is None else show(value)})
    order = list(FIELDS)
    for t in tables.values():
        t["列"].sort(key=lambda c: order.index(c["键"]) if c["键"] in order else len(order))
        t["行"] = [{"序号": i, "值": [cells.get(c["键"], "") for c in t["列"]]} for i, cells in sorted(t["行"].items())]
    return {"单项": singles, "表格": list(tables.values())}


# ───────────────────────── 核对规则：表达式的中文读法 ─────────────────────────
_OPS = {ast.Eq: "=", ast.NotEq: "≠", ast.Lt: "<", ast.LtE: "≤", ast.Gt: ">", ast.GtE: "≥",
        ast.In: "属于", ast.NotIn: "不属于", ast.Add: "+", ast.Sub: "−", ast.Mult: "×", ast.Div: "÷"}


class _Reader:
    def __init__(self, scope: str | None = None) -> None:
        self.scope = scope      # all_of / any_of 的子表达式里，裸字段名相对于这个列表

    def path(self, node: ast.AST) -> str | None:
        parts: list[str] = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if not isinstance(node, ast.Name):
            return None
        parts.append(node.id)
        return ".".join(reversed(parts))

    def name(self, path: str) -> str:
        if self.scope and f"{self.scope}.{path}" in FIELDS:
            return FIELDS[f"{self.scope}.{path}"]
        if path in FIELDS:
            section = SECTIONS.get(path.split(".", 1)[0], "")
            return f"「{section} · {FIELDS[path]}」" if section and section != FIELDS[path] else f"「{FIELDS[path]}」"
        if path in SECTIONS:
            return f"「{SECTIONS[path]}」"
        return path

    def sub(self, source: ast.AST, scope: str | None) -> str:
        if isinstance(source, ast.Constant) and isinstance(source.value, str):
            return _Reader(scope).read(ast.parse(source.value, mode="eval").body)
        return self.read(source)

    def read(self, n: ast.AST, nested: bool = False) -> str:
        if isinstance(n, ast.BoolOp):
            text = (" 且 " if isinstance(n.op, ast.And) else " 或 ").join(self.read(v, True) for v in n.values)
            return f"（{text}）" if nested else text
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return f"并非（{self.read(n.operand)}）"
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            return "−" + self.read(n.operand, True)
        if isinstance(n, ast.Compare) and len(n.ops) == 1:
            left, right = n.left, n.comparators[0]
            if isinstance(right, ast.Constant) and isinstance(right.value, bool) and isinstance(n.ops[0], (ast.Eq, ast.NotEq)):
                yes = right.value == isinstance(n.ops[0], ast.Eq)
                return f"{self.read(left, True)}为“{'是' if yes else '否'}”"
            return f"{self.read(left, True)} {_OPS[type(n.ops[0])]} {self.read(right, True)}"
        if isinstance(n, ast.BinOp):
            text = f"{self.read(n.left, True)} {_OPS[type(n.op)]} {self.read(n.right, True)}"
            return f"（{text}）" if nested else text
        if isinstance(n, ast.Constant):
            if isinstance(n.value, bool) or n.value is None:
                return show(n.value)
            return f"“{n.value}”" if isinstance(n.value, str) else str(n.value)
        if isinstance(n, (ast.List, ast.Tuple)):
            return "、".join(self.read(e) for e in n.elts)
        if isinstance(n, (ast.Name, ast.Attribute)):
            path = self.path(n)
            if path in ("True", "False", "None"):
                return show({"True": True, "False": False, "None": None}[path])
            return self.name(path) if path else ast.unparse(n)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
            return self.call(n.func.id, n.args)
        raise ValueError(ast.dump(n))

    def call(self, fn: str, a: list[ast.AST]) -> str:
        r = self.read
        if fn == "exists":
            return f"有{r(a[0])}"
        if fn == "filled":
            return f"{r(a[0])}已填写"
        if fn in ("all_of", "any_of"):
            scope = self.path(a[0])
            if self.scope and scope and "." not in scope:
                scope = f"{self.scope}.{scope}"
            how = "的每一条都满足" if fn == "all_of" else "至少有一条满足"
            return f"{r(a[0])}{how}［{self.sub(a[1], scope)}］"
        if fn == "count":
            if len(a) == 1:
                return f"{r(a[0])}的条数"
            return f"{r(a[0])}中满足［{self.sub(a[1], self.path(a[0]))}］的条数"
        if fn in ("minutes_between", "days_between"):
            return f"从{r(a[0])}到{r(a[1])}的{'分钟数' if fn == 'minutes_between' else '天数'}"
        if fn == "same":
            return f"{r(a[0])}与{r(a[1])}一致"
        if fn == "limit":
            table, key = (x.value for x in a)       # type: ignore[attr-defined]
            return LIMIT_PHRASES.get(table, "{key}的限值（" + cn(table) + "）").format(key=key)
        if fn == "lookup":
            scope = self.path(a[0])
            key, value = (FIELDS.get(f"{scope}.{x.value}", x.value) for x in (a[1], a[3]))   # type: ignore[attr-defined]
            same = f"与本条{r(a[2])}相同" if isinstance(a[2], ast.Name) else f"为{r(a[2])}"
            return f"{r(a[0])}里{key}{same}的那一条的{value}"
        if fn == "subset":
            return f"{r(a[1])}包含全部这些项：{r(a[0])}"
        if fn == "disjoint":
            return f"{r(a[0])}与{r(a[1])}没有相同的项"
        if fn == "contains":
            return f"{r(a[0])}含有{r(a[1])}"
        if fn == "other_gases_ok":
            return f"{r(a[0])}在{r(a[1])}中均有逐项实测浓度且不大于对应容许浓度"
        if fn == "reentry_ok":
            return f"{r(a[1])}的每次再次进入前均已重新通风，且{r(a[0])}的采样时间在中断之后、实测浓度与判定均合格"
        raise ValueError(fn)


def read_expr(expr: str | None) -> str | None:
    """把适用条件或核对规则读成中文；读不了就返回 None（页面只显示原表达式）。"""
    if not expr or not str(expr).strip():
        return None
    try:
        return _Reader().read(ast.parse(str(expr), mode="eval").body)
    except (SyntaxError, ValueError, KeyError, IndexError, AttributeError, TypeError):
        return None
