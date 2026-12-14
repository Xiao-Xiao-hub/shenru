"""材料核查和认定共用的文件行业范围。"""
from __future__ import annotations

import re
import unicodedata

from ..store import Node, scope_text

_PRODUCTION = "危险化学品生产"
_STORAGE = "危险化学品经营带储存"
_NO_STORAGE = "危险化学品经营不带储存"
_LEGACY = "危险化学品生产经营"

INDUSTRY_ENUMS: tuple[str, ...] = (
    "冶金", "有色", "建材", "机械", "轻工", "纺织", "烟草", "商贸",
    "市政", "建筑施工", "农业", "化工", "医药", "船舶",
    "危险化学品生产", "危险化学品经营（带储存）", "危险化学品经营（不带储存）",
    "危险化学品生产经营", "其他",
)
_CANONICAL_BY_KEY = {
    _PRODUCTION: "危险化学品生产",
    _STORAGE: "危险化学品经营（带储存）",
    _NO_STORAGE: "危险化学品经营（不带储存）",
    _LEGACY: "危险化学品生产经营",
}


def _industry(value: str) -> str:
    text = unicodedata.normalize("NFKC", value).strip().replace("危化品", "危险化学品")
    text = re.sub(r"[()\s、，,]", "", text).replace("企业", "").removesuffix("行业")
    text = text.removesuffix("单位").replace("带有储存", "带储存").replace("含有储存", "含储存")
    if text in ("船舶作业", "船舶的有限空间作业", "船舶有限空间作业"):
        return "船舶"
    if text in ("化工厂", "化学工业"):
        return "化工"
    if text in ("制药", "药厂", "制药厂", "医药制造", "医药制造业"):
        return "医药"
    if "危险化学品" in text and "经营" in text:
        if text.startswith(_PRODUCTION) and ("带储存" not in text and "不带储存" not in text and "无储存" not in text):
            return _LEGACY
        if any(s in text for s in ("不带储存", "无储存", "不含储存", "不储存")):
            return _NO_STORAGE
        if any(s in text for s in ("带储存", "含储存", "有储存")):
            return _STORAGE
        return "危险化学品经营"
    return text


def canonical_industry(value: str) -> str:
    """将表单中的危化细分及同义写法归一到标准行业枚举值；无法归类的原样返回。"""
    raw = value.strip()
    if raw in INDUSTRY_ENUMS:
        return raw
    key = _industry(raw)
    if key in _CANONICAL_BY_KEY:
        return _CANONICAL_BY_KEY[key]
    if key in INDUSTRY_ENUMS:
        return key
    return raw


def scope_reason(doc: Node, industry: str | None) -> str:
    """空字符串表示可纳入。未填行业暂按适用，另在结果里披露假设。"""
    if not industry or not industry.strip():
        return ""
    # 旧图谱只有合称。新种子把生产和带储存经营登记为这个范围的两个分项。
    groups = doc.props.get("scope_members", {_LEGACY: [_PRODUCTION, _STORAGE]})
    excluded = {_industry(member) for group in doc.props.get("scope_excluded") or []
                for member in groups.get(group, [group])}
    only = {_industry(x) for x in doc.props.get("scope_industries") or []}
    key = _industry(industry)
    if _STORAGE in excluded and key in ("危险化学品", "危险化学品经营"):
        return f"行业“{industry}”需补充是否生产、经营是否带储存，才能判断《{doc.label}》是否适用。"
    if key in excluded or (only and key not in only):
        return f"行业“{industry}”不在《{doc.label}》适用范围内。"
    return ""


def industry_note(documents: list[Node], industry: str | None) -> str:
    if industry and industry.strip():
        return ""
    limits = []
    for doc in documents:
        excluded = scope_text(doc.props.get("scope_excluded") or [])
        only = doc.props.get("scope_industries")
        if excluded:
            limits.append(f"若本次作业属于{'、'.join(excluded)}，则本标准不适用（《{doc.label}》）。")
        if only:
            limits.append(f"《{doc.label}》限于{'、'.join(only)}。")
    return "未提供行业，按适用处理。" + "".join(limits)
