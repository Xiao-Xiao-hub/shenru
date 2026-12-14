"""材料的栏目词典与规范值转换；只处理人能看见的表格内容。"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

NOTICE = "演示材料（人工构造，非真实企业记录）"
CHOICES = {
    "bool": ("是", "否"), "agree": ("同意", "不同意"),
    "approve": ("批准", "不批准"), "enter": ("同意进入", "不同意进入"),
    "pass": ("通过", "不通过"), "confirm": ("是", "否", "不涉及"),
}
MISSING = object()


@lru_cache(maxsize=1)
def aliases() -> dict:
    path = Path(__file__).resolve().parents[2] / "data/seed/form_aliases.yaml"
    if not path.exists():
        path = Path(__file__).with_name("form_aliases.yaml")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def plain(value: Any) -> Any:
    """去除输入出处，输出文件中不夹带原事实或原锚点。"""
    if isinstance(value, dict):
        if "v" in value and set(value) <= {"v", "a", "c", "raw"}:
            return plain(value["v"])
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain(v) for v in value]
    if isinstance(value, (date, datetime)):
        return value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
    return value


def get(data: dict, path: str, default: Any = MISSING) -> Any:
    for part in path.split("."):
        if isinstance(data, dict) and "v" in data and set(data) <= {"v", "a", "c", "raw"}:
            data = data["v"]
        if not isinstance(data, dict) or part not in data:
            return default
        data = data[part]
    return data


def norm(text: str) -> str:
    """栏目名比对用的规范写法：去掉空白和标点。“丶”是拍照件里顿号常被识别成的字，一并去掉。"""
    return re.sub(r"[\s:：,，。.;；()（）/、丶\-]", "", unicodedata.normalize("NFKC", text))


def names(spec: list) -> list[str]:
    return [spec[0], *spec[2:]]


class UnitError(ValueError):
    """数值可辨认，但单位缺失、多选或与字段白名单不匹配。"""


UNIT_PATTERNS: tuple[tuple[str, str], ...] = (
    ("%VOL", r"%\s*(?:vol|v0l)"),
    ("%LEL", r"%\s*(?:lel|1el|iei)"),
    ("ppm", r"ppm"),
    ("mg/m3", r"mg\s*/\s*m[³3]"),
    ("V", r"(?:v|伏)"),
    ("米", r"(?:米|m)"),
)
_NUM_UNIT = re.compile(r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*(.*?)\s*$")


def canonical_unit(raw_unit: str) -> str | None:
    u = unicodedata.normalize("NFKC", raw_unit).strip()
    if not u:
        return ""
    for canon, pat in UNIT_PATTERNS:
        if re.fullmatch(pat, u, re.I):
            return canon
    return None


def heading_unit(heading: str) -> str:
    text = unicodedata.normalize("NFKC", heading).strip()
    if not text:
        return ""
    if re.search(r"[☑□✓✔]", text):
        checked = [x.strip() for x in re.findall(r"[☑✓✔]\s*([^☑□✓✔）)]+)", text) if x.strip()]
        if len(checked) > 1:
            raise UnitError("表头检测单位多选，无法确定唯一单位")
        if not checked:
            return ""
        canon = canonical_unit(checked[0])
        if canon is None:
            raise UnitError(f"表头勾选单位无法识别：{checked[0]}")
        return canon
    for group in reversed(re.findall(r"[（(]([^）)]+)[）)]", text)):
        g = group.strip()
        canon = canonical_unit(g)
        if canon:
            return canon
        if g == "%" or re.fullmatch(r"%?\s*[A-Za-z]+(?:/[A-Za-z0-9³]+)?", g):
            if g.upper() not in ("O2", "LEL", "H2S", "CO"):
                return g
    for canon, pat in UNIT_PATTERNS[:4]:
        if re.search(pat, text, re.I):
            return canon
    return ""


def field_units(path: str) -> list[str] | None:
    u = aliases().get("units", {})
    if path in u:
        return list(u[path])
    plain_path = re.sub(r"\.\d+\.", ".", re.sub(r"\[\d+\]", "", path))
    if plain_path in u:
        return list(u[plain_path])
    if plain_path.startswith("gas.") and plain_path.rsplit(".", 1)[-1] in u:
        return list(u[plain_path.rsplit(".", 1)[-1]])
    return None


def _number_with_unit(text: str, allowed_units: tuple[str, ...] | list[str] | None = None,
                      *, heading: str = "") -> tuple[float | int, str]:
    norm_text = unicodedata.normalize("NFKC", text).strip()
    match = _NUM_UNIT.fullmatch(norm_text)
    if not match:
        raise ValueError("数值无法识别")
    value = float(match[1])
    num: float | int = int(value) if value.is_integer() else value
    raw_unit = match[2].strip()
    if allowed_units is None:
        if raw_unit:
            raise UnitError(f"未指定允许单位时不能剥离单位：{raw_unit}")
        return num, ""
    allowed = tuple(allowed_units)
    h_unit = heading_unit(heading) if heading else ""
    if h_unit and h_unit not in allowed:
        raise UnitError(f"表头单位 {h_unit} 与允许单位 {'/'.join(allowed)} 不匹配")
    if raw_unit:
        c_unit = canonical_unit(raw_unit)
        if not c_unit or c_unit not in allowed:
            raise UnitError(f"读数单位 {raw_unit} 与允许单位 {'/'.join(allowed)} 不匹配")
        if h_unit and c_unit != h_unit:
            raise UnitError(f"读数单位 {c_unit} 与表头单位 {h_unit} 不一致")
        return num, c_unit
    if not h_unit:
        raise UnitError(f"缺少单位（需要 {'/'.join(allowed)}）")
    return num, h_unit


def number(text: str, allowed_units: tuple[str, ...] | list[str] | None = None, *, heading: str = "") -> float | int:
    return _number_with_unit(text, allowed_units, heading=heading)[0]


def date_text(value: str, with_time: bool) -> str:
    dt = datetime.strptime(value, "%Y-%m-%d %H:%M" if with_time else "%Y-%m-%d")
    result = f"{dt.year}年{dt.month}月{dt.day}日"
    return result + f" {dt.hour}时{dt.minute:02d}分" if with_time else result


def display(value: Any, kind: str, signer: str = "", raw: str = "") -> str:
    value = plain(value)
    if value is None:
        return "未填写"
    if kind in CHOICES:
        chosen = value if kind == "confirm" else CHOICES[kind][0 if value else 1]
        return "  ".join(("☑" if x == chosen else "□") + x for x in CHOICES[kind])
    if kind == "tick":
        return "☑" if value else "□"
    if kind == "sign":
        return "签字：" + ((signer or "已签（姓名未提供）") if value else "")
    if kind in ("date", "datetime"):
        return date_text(str(value), kind == "datetime")
    if kind == "list":
        return "；".join(str(x) for x in value) if value else "无"
    if kind == "gas_number":
        if raw and re.search(r"mg/m[³3]", raw, re.I):
            # raw 是原表写法；核验换算由生成端调用方负责，解析仍只读材料。
            return raw
        return f"{value:g} ppm"
    return str(value)


_SIGN_NO = frozenset({"", "未签字", "未签", "未签署", "无", "无签字", "空白", "未填", "未填写", "否", "—", "——", "--", "-", "/", "／"})
_SIGN_UNKNOWN = frozenset({"待签", "待签字", "待签署", "待补", "待补签", "无法辨认", "字迹不清", "看不清", "?", "？"})


def convert(text: str, kind: str, *, gas: str = "", heading: str = "",
            allowed_units: tuple[str, ...] | list[str] | None = None) -> Any:
    original = text.strip()
    if kind == "text" and original and original != "未填写":
        return original
    text = unicodedata.normalize("NFKC", text).strip()
    if text == "未填写":
        return None
    if not text:
        raise ValueError("栏目未填写")
    if kind in CHOICES:
        selected = re.findall(r"[☑✓✔]\s*([^☑□✓✔]+)", text)
        selected = [x.strip() for x in selected]
        if not selected and text in CHOICES[kind]:
            selected = [text]
        if len(selected) != 1 or selected[0] not in CHOICES[kind]:
            raise ValueError("勾选结果为空、冲突或无法辨认")
        return selected[0] if kind == "confirm" else selected[0] == CHOICES[kind][0]
    if kind == "tick":
        if text in ("☑", "✓", "✔"):
            return True
        if text == "□":
            return False
        raise ValueError("勾选框无法辨认")
    if kind == "sign":
        if not re.search(r"签字\s*[:：]", text):
            raise ValueError("缺少可识别的签字栏")
        sig = re.split(r"签字\s*[:：]", text, maxsplit=1)[1].strip()
        sig_clean = re.sub(r"^[\s()（）]+|[\s()（）]+$", "", sig)
        if not sig_clean or sig_clean in _SIGN_NO or "未签" in sig_clean:
            return False
        if sig_clean in _SIGN_UNKNOWN or any(w in sig_clean for w in ("待签", "待补签", "无法辨认", "字迹不清", "看不清")):
            raise ValueError(f"签字状态待确认或无法辨认：{sig}")
        return True
    if kind in ("date", "datetime"):
        parts = re.findall(r"\d+", text)
        count = 5 if kind == "datetime" else 3
        if len(parts) != count:
            raise ValueError("日期时间无法识别")
        dt = datetime(*map(int, parts))
        return dt.strftime("%Y-%m-%d %H:%M" if count == 5 else "%Y-%m-%d")
    if kind == "list":
        return [] if text == "无" else [s.strip() for s in re.split(r"[；;、\n]+", original) if s.strip()]
    if kind in ("number", "gas_number"):
        units = allowed_units if allowed_units is not None else (("ppm", "mg/m3") if kind == "gas_number" else None)
        value, eff_unit = _number_with_unit(text, units, heading=heading)
        if eff_unit == "mg/m3" and gas in ("H2S", "CO"):
            scaled = round(value * {"H2S": 7 / 10, "CO": 25 / 30}[gas], 10)
            value = int(scaled) if float(scaled).is_integer() else scaled
        return value
    return text


@dataclass
class Cell:
    text: str
    location: dict = field(default_factory=dict)
    confidence: float = 1.0


@dataclass
class Table:
    title: str
    rows: list[list[Cell]]


@dataclass
class Form:
    title: str
    tables: list[Table]
    texts: list[str] = field(default_factory=list)


def cells(rows: list[list[str]]) -> list[list[Cell]]:
    return [[Cell(text) for text in row] for row in rows]
