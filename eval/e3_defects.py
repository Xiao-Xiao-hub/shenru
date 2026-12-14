"""E3 作业材料核查评测：缺陷目录与带缺陷材料包的生成。

做法：以一份合规的示例作业为底，按目录往里埋缺陷（每种缺陷都是对事实的一个确定性改动），
得到“材料包 + 该包里应被发现的问题清单”。材料是人工构造的（会明确标注），缺陷类型取自
真实事故调查报告和处罚文书里反复出现的问题（source 字段写明对应的管理环节或案例类型）。

每个缺陷给出 expect：{义务编号后缀: 预期状态}。只列该缺陷直接导致的结论；
评测时比较“被判为有问题的义务集合”和各包的结论（可作业/需补证/不得作业）。
"""
from __future__ import annotations

import copy
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import yaml

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "data/seed/sample_jobs/sewage-ok.yaml"
GB, M13 = "OB.GB46768-2025.", "OB.MEM13-2023."
PROBLEM = {"violated", "conflict", "missing_evidence", "unsupported_claim", "needs_manual_review", "applicability_unknown"}


def expected_decision(expect: dict[str, str], severity: dict[str, str]) -> str:
    """E3 底稿有适用且已满足的义务。缺陷目录只列变差的项目，空目录表示底稿合规。"""
    blocking = {status for ob, status in expect.items() if severity[ob] == "blocking"}
    if blocking & {"violated", "conflict"}:
        return "不得作业"
    if blocking & {"missing_evidence", "unsupported_claim", "needs_manual_review", "applicability_unknown"}:
        return "需补证"
    return "可作业"


@dataclass
class Defect:
    id: str
    title: str                      # 给人看的缺陷描述
    source: str                     # 现实依据：哪类事故原因 / 处罚事由
    mutate: Callable[[dict[str, Any]], None]
    expect: dict[str, str]          # 义务编号 → 预期状态
    group: str                      # 互斥组：同组缺陷不同时埋（它们改的是同一处）


def _set(path: str, value: Any) -> Callable[[dict[str, Any]], None]:
    def f(facts: dict[str, Any]) -> None:
        cur = facts
        parts = path.split(".")
        for p in parts[:-1]:
            cur = cur[int(p)] if p.isdigit() else cur[p]
        last = parts[-1]
        if last.isdigit():
            cur[int(last)] = value
        else:
            cur[last] = value
    return f


def _del(section: str) -> Callable[[dict[str, Any]], None]:
    return lambda facts: facts.pop(section, None)


def _many(*fs: Callable[[dict[str, Any]], None]) -> Callable[[dict[str, Any]], None]:
    def f(facts: dict[str, Any]) -> None:
        for g in fs:
            g(facts)
    return f


DEFECTS: list[Defect] = [
    # ── 气体检测与环境判定（事故最常见的直接原因：未检测、检测不合格仍进入）
    Defect("gas-h2s-over", "进入前复测硫化氢 12 ppm，超过 7 ppm，进入确认表仍勾“检测合格”", "未执行先通风再检测后作业 / 检测不合格仍作业",
           _set("gas.recheck.2.H2S", 12), {GB + "5.9.1.c": "conflict", GB + "5.11.2": "missing_evidence"}, "gas-recheck"),
    Defect("gas-o2-low", "进入前复测氧含量 18.6%，低于 19.5%", "缺氧窒息类事故",
           _set("gas.recheck.2.O2", 18.6), {GB + "5.9.1.a": "conflict", GB + "5.11.2": "missing_evidence"}, "gas-recheck"),
    Defect("gas-no-recheck", "初始检测不合格，机械通风后没有复测就进入", "通风后未再检测",
           lambda f: f["gas"].pop("recheck"),
           {GB + "5.9.2": "missing_evidence", GB + "5.11.1": "missing_evidence", GB + "5.9.1.a": "conflict", GB + "5.9.1.c": "conflict",
            GB + "5.9.1.b": "satisfied"}, "gas-recheck"),
    Defect("gas-verdict-wrong", "初始检测第 3 点硫化氢 15 ppm，记录表却判“合格”", "检测记录流于形式",
           _set("gas.initial.2.verdict", "合格"), {GB + "5.9.1.verdict": "violated"}, "gas-initial"),
    Defect("gas-missing-co", "初始检测漏测一氧化碳", "检测项目不全",
           lambda f: [r.pop("CO") for r in f["gas"]["initial"]],
           {GB + "5.8.2": "violated"}, "gas-initial"),
    Defect("gas-two-points", "竖向 4.5 m 的池子只测了 2 个点", "检测点不足，未测到底部",
           lambda f: f["gas"]["initial"].pop(1), {GB + "5.8.6.a": "violated"}, "gas-initial"),
    Defect("gas-after-entry", "复测时间晚于实际进入时间（先进入、后补检测记录）", "先作业后补记录",
           lambda f: [r.__setitem__("time", "2026-06-03 09:4%d" % i) for i, r in enumerate(f["gas"]["recheck"])],
           {GB + "5.9.1.before-entry": "conflict", M13 + "A14.P1": "conflict"}, "gas-recheck"),
    Defect("gas-other-space", "气体检测记录表写的是“2号厌氧池”，不是本次作业的 1 号污水调节池", "拿其他空间的记录充数",
           _set("gas.space_name", "2号厌氧池"), {GB + "8.2.same-space": "violated"}, "gas-space"),
    Defect("gas-unsigned", "检测记录没有检测人员签字", "记录不规范",
           _set("gas.inspector.signed", False), {GB + "5.8.7": "violated"}, "gas-sign"),
    Defect("gas-during-sparse", "作业 105 分钟只有 2 条作业中监测记录", "作业中未持续监测",
           lambda f: f["gas"].__setitem__("during", f["gas"]["during"][:2]), {GB + "6.2.3": "violated"}, "gas-during"),
    Defect("detector-expired", "气体检测报警仪上次校准是 2024-11-02，已超过一年", "检测仪器未定期检定校准",
           _set("equipment.detector.calibrated_on", "2024-11-02"), {GB + "4.5.2.d": "violated", M13 + "A13.P1": "violated"}, "detector"),
    # ── 审批、交底、进入确认
    Defect("permit-unapproved", "审批表上作业审批人未签字批准", "未经审批擅自作业",
           _many(_set("permit.approver.approved", False), _set("permit.approver.signed", False)),
           {GB + "5.2.1": "violated", M13 + "A7.P3": "violated"}, "approver"),
    Defect("permit-late", "审批时间 09:40，晚于实际进入时间 09:20", "先作业后补审批",
           _set("permit.approver.time", "2026-06-03 09:40"), {GB + "5.2.1.before-entry": "violated", M13 + "A7.P3": "violated"}, "approver"),
    Defect("permit-approver-role", "存在硫化氢中毒风险，但审批人不是主要负责人也不是其书面委托的人", "审批层级不符合要求",
           _set("permit.approver.role", "其他"), {M13 + "A7.P2": "violated"}, "approver-role"),
    Defect("briefing-missing", "进入确认表勾了“已交底”，但没有安全交底记录", "未进行安全交底",
           _del("briefing"), {GB + "5.3": "unsupported_claim", GB + "5.3.content": "missing_evidence", GB + "5.3.before-entry": "missing_evidence",
                              M13 + "A14.P2": "unsupported_claim"}, "briefing"),
    Defect("briefing-absent-operator", "作业人孙强不在交底签字名单里", "交底不到全员",
           _set("briefing.attendees", ["李卫东", "赵明"]), {GB + "5.3": "conflict", M13 + "A14.P2": "conflict"}, "briefing"),
    Defect("entry-unsigned", "进入确认表作业负责人没有签字同意", "未经确认即进入",
           _many(_set("entry.supervisor.agree", False), _set("entry.supervisor.signed", False)), {GB + "6.1": "violated"}, "entry"),
    Defect("entry-other-no", "进入确认表编号与审批表不一致", "材料不是同一次作业",
           _set("entry.no", "YXKJ-2026-015"), {GB + "6.1.same-no": "violated"}, "entry-no"),
    Defect("outside-window", "实际进入时间 13:10，超出审批的计划时间（08:30–12:00）", "超出审批时段作业",
           _many(_set("entry.actual_start", "2026-06-03 13:10"), _set("entry.supervisor.time", "2026-06-03 13:05"),
                 _set("completion.actual_end", "2026-06-03 14:40"),
                 lambda f: [r.__setitem__("time", "2026-06-03 13:%02d" % (20 + 15 * i) if i < 3 else "2026-06-03 14:%02d" % (5 + 15 * (i - 3)))
                            for i, r in enumerate(f["gas"]["during"])]),
           {GB + "5.2.2.window": "violated"}, "window"),
    # ── 人员、培训、监护（盲目施救、无监护是伤亡扩大的常见原因）
    Defect("training-expired", "作业人赵明的专题培训是 2025-04-01，已超过一年，审批表却勾“全员培训合格”", "未按规定培训",
           _set("training.records.2.date", "2025-04-01"), {GB + "4.4.3": "conflict", M13 + "A9.P1": "violated"}, "training"),
    Defect("training-missing-person", "作业人孙强没有培训记录", "未经培训上岗",
           lambda f: f["training"]["records"].pop(3),
           {GB + "4.4.1": "missing_evidence", GB + "4.4.3": "unsupported_claim", M13 + "A9.P1": "missing_evidence", M13 + "A9.P2": "unsupported_claim"},
           "training"),
    Defect("attendant-is-operator", "监护人李卫东同时被列为作业人", "监护人进入有限空间参与作业",
           lambda f: f["permit"]["operators"].append("李卫东"), {GB + "6.3.1": "violated", M13 + "A15.P1": "violated"}, "attendant"),
    Defect("no-attendant", "审批表没有填写监护人", "未设监护人",
           lambda f: f["permit"].pop("attendant"),
           {GB + "6.3.1": "violated", GB + "5.2.2": "violated", M13 + "A5.P1": "violated", M13 + "A15.P1": "violated",
            GB + "5.3": "unsupported_claim", M13 + "A5.P2": "missing_evidence"}, "attendant"),
    # ── 防护、通风、隔离
    Defect("ppe-no-respirator", "清淤作业（浓度可能突然升高）只配了安全帽和安全带，没有呼吸器", "未佩戴呼吸防护用品",
           _set("ppe.items", ["安全帽", "全身式安全带", "安全绳"]), {GB + "5.12.2": "conflict"}, "ppe"),
    Defect("vent-not-continuous", "清淤作业过程中没有持续通风", "作业中未持续通风",
           _set("ventilation.continuous", False), {GB + "6.2.4": "violated", GB + "6.2.4.mechanical": "violated", M13 + "A15.P3": "violated"}, "vent"),
    Defect("vent-natural-during", "清淤作业过程中仅保持持续自然通风，未持续机械通风", "特定高风险工况仅自然通风",
           _set("ventilation.continuous_mechanical", False), {GB + "6.2.4.mechanical": "violated"}, "vent"),
    Defect("vent-oxygen", "用纯氧通风", "违规使用纯氧通风引发燃爆",
           _set("ventilation.medium", "纯氧"), {GB + "5.10.1": "violated"}, "vent-medium"),
    Defect("equipment-not-exproof", "存在沼气燃爆风险，但电气设备不符合防爆要求", "爆炸危险场所使用非防爆设备",
           _set("equipment.explosion_proof", False), {GB + "4.5.2.a": "violated", M13 + "A14.P1.explosive": "violated"}, "exproof"),
    Defect("isolation-missing", "存在需隔离的进水阀门，但没有隔离和上锁挂牌记录，进入确认表却勾“已隔离”", "未有效隔离导致物料涌入",
           _del("isolation"), {GB + "5.6.1": "unsupported_claim"}, "isolation"),
    Defect("lighting-36v", "潮湿环境使用 36 V 照明", "照明电压超限",
           _set("equipment.lighting_voltage", 36), {GB + "4.5.2.g": "violated"}, "lighting"),
    # ── 日常管理（处罚文书里最常见的事由）
    Defect("no-ledger-entry", "1 号污水调节池不在有限空间管理台账里", "未辨识有限空间 / 未建立台账",
           lambda f: f["ledger"]["entries"].pop(0), {GB + "4.1.1": "violated", M13 + "A6.P1": "violated"}, "ledger"),
    Defect("no-warning-sign", "出入口没有安全警示标志", "未设置明显的安全警示标志",
           _set("site.warning_sign", False), {GB + "4.2.1": "violated", M13 + "A11.P1": "violated"}, "sign"),
    Defect("no-drill", "半年内没有现场处置方案演练记录（上次演练 2025-09-10）", "未按规定组织演练",
           _set("emergency.drills.0.date", "2025-09-10"), {GB + "4.6.2": "violated"}, "drill"),
    Defect("no-risk-assessment", "审批表勾了“已风险评估”，但没有风险评估记录", "未进行风险辨识评估",
           _del("risk"), {GB + "5.1.1": "unsupported_claim", GB + "5.8.1": "missing_evidence",
                          GB + "5.8.2.targeted": "applicability_unknown"}, "risk"),
    Defect("completion-not-closed", "完工验收表“出入口已关闭”未确认", "作业后未封闭出入口",
           _set("completion.check.closed", False), {GB + "7.1.1.c": "violated"}, "completion"),
]

BY_ID = {d.id: d for d in DEFECTS}


def base_facts() -> dict[str, Any]:
    return yaml.safe_load(BASE.read_text(encoding="utf-8"))["facts"]


def make_case(defect_ids: list[str]) -> tuple[dict[str, Any], dict[str, str]]:
    """埋入给定缺陷，返回 (事实, 预期有问题的义务及状态)。同一义务被多个缺陷影响时，以后埋的为准。"""
    facts = copy.deepcopy(base_facts())
    expect: dict[str, str] = {}
    for d in defect_ids:
        BY_ID[d].mutate(facts)
        expect.update(BY_ID[d].expect)
    return facts, expect


def sample_cases(n: int = 60, seed: int = 20261117, max_defects: int = 4) -> list[dict[str, Any]]:
    """可复现地抽取 n 个材料包：约 1/6 无缺陷，其余埋 1–max_defects 个互不冲突的缺陷。每种缺陷至少单独出现一次。"""
    rng = random.Random(seed)
    cases: list[dict[str, Any]] = [{"id": f"E3-single-{d.id}", "defects": [d.id]} for d in DEFECTS]
    clean = max(1, n // 6)
    cases += [{"id": f"E3-clean-{i + 1}", "defects": []} for i in range(clean)]
    i = 0
    while len(cases) < n:
        k = rng.randint(2, max_defects)
        picked: list[Defect] = []
        for d in rng.sample(DEFECTS, len(DEFECTS)):
            if len(picked) < k and all(d.group != p.group and not (set(d.expect) & set(p.expect)) for p in picked):
                picked.append(d)
        i += 1
        cases.append({"id": f"E3-multi-{i:02d}", "defects": [d.id for d in picked]})
    return cases
