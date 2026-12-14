"""义务的适用条件与核查条件所用的小表达式语言。

特点：
- 确定性求值，不调用模型；语法是 Python 表达式的一个白名单子集。
- 三值逻辑：True（满足）/ False（不满足）/ None（证据缺失，无法判断）。
- 求值时记录读过哪些事实路径、哪些路径缺失，供决策链和依赖台账使用。

事实是嵌套字典。叶子可以是裸值，也可以是 {"v": 值, "a": 锚点, "c": 置信度}。
路径写法：permit.approver.signed、gas.initial（列表）等。

可用函数：
  exists(p)               路径是否存在（恒为真/假）
  filled(p)               字段已填写（整份记录都没提供时为“缺证据”）
  all_of(p, "子表达式")     列表每一项都满足；子表达式里可直接用该项的字段名
  any_of(p, "子表达式")     列表至少一项满足
  count(p[, "子表达式"])    列表项数（或满足条件的项数）
  minutes_between(a, b)   b 减 a 的分钟数；days_between 同理
  same(a, b)              归一化后相等
  limit(表名, 键)          查阈值表（如气体报警值）
  lookup(p, "键字段", 键值, "取值字段")  在另一个列表里按键找到一条记录并取它的字段（跨表关联）
  subset(a, b)            列表 a 的每一项都在列表 b 里
  disjoint(a, b)          两个列表没有共同项
  contains(a, x)          列表 a 含有 x
"""
from __future__ import annotations

import ast
import operator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

_MISSING = object()


class ExprError(ValueError):
    pass


@dataclass
class Result:
    value: bool | None
    used: set[str] = field(default_factory=set)
    missing: set[str] = field(default_factory=set)
    anchors: set[str] = field(default_factory=set)
    limits: set[str] = field(default_factory=set)
    manual_review: bool = False


@dataclass(frozen=True)
class _Range:
    lo: int | float
    hi: int | float


def _cmp_range(op: ast.cmpop, left: Any, right: Any) -> bool | object:
    l_lo, l_hi = (left.lo, left.hi) if isinstance(left, _Range) else (left, left)
    r_lo, r_hi = (right.lo, right.hi) if isinstance(right, _Range) else (right, right)
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (l_lo, l_hi, r_lo, r_hi)):
        return _MISSING
    if isinstance(op, ast.Lt):
        return True if l_hi < r_lo else (False if l_lo >= r_hi else _MISSING)
    if isinstance(op, ast.LtE):
        return True if l_hi <= r_lo else (False if l_lo > r_hi else _MISSING)
    if isinstance(op, ast.Gt):
        return True if l_lo > r_hi else (False if l_hi <= r_lo else _MISSING)
    if isinstance(op, ast.GtE):
        return True if l_lo >= r_hi else (False if l_hi < r_lo else _MISSING)
    if isinstance(op, ast.Eq):
        if l_lo == l_hi == r_lo == r_hi:
            return True
        return False if (l_hi < r_lo or l_lo > r_hi) else _MISSING
    if isinstance(op, ast.NotEq):
        if l_hi < r_lo or l_lo > r_hi:
            return True
        return False if (l_lo == l_hi == r_lo == r_hi) else _MISSING
    return _MISSING


def _unwrap(x: Any) -> tuple[Any, str | None]:
    if isinstance(x, dict) and "v" in x and set(x) <= {"v", "a", "c", "raw"}:
        return x["v"], x.get("a")
    return x, None


def parse_time(x: Any) -> datetime | None:
    if isinstance(x, datetime):
        return x
    if not isinstance(x, str):
        return None
    s = x.strip().replace("/", "-").replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _norm(x: Any) -> Any:
    return "".join(x.split()) if isinstance(x, str) else x


_CMP: dict[type, Callable[[Any, Any], bool]] = {
    ast.Eq: lambda a, b: _norm(a) == _norm(b), ast.NotEq: lambda a, b: _norm(a) != _norm(b),
    ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge,
    ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b,
}
_ARITH: dict[type, Callable[[Any, Any], Any]] = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
}


class Evaluator:
    def __init__(self, facts: dict[str, Any], tables: dict[str, dict[str, Any]] | None = None) -> None:
        self.facts = facts
        self.tables = tables or {}

    def eval(self, expr: str) -> Result:
        res = Result(None)
        if not expr or not expr.strip():
            res.value = True
            return res
        try:
            tree = ast.parse(expr.strip(), mode="eval")
        except SyntaxError as e:
            raise ExprError(f"表达式语法错误: {expr!r}: {e}") from e
        v = self._ev(tree.body, res, [])
        if isinstance(v, _Range):
            res.value = True if (v.lo > 0 or v.hi < 0) else (False if v.lo == 0 and v.hi == 0 else None)
        else:
            res.value = None if v is _MISSING or v is None else bool(v)
        return res

    # ----- 取值 -----
    def _path(self, node: ast.AST) -> list[str] | None:
        parts: list[str] = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name):
            parts.append(node.id)
            return parts[::-1]
        return None

    def _scoped_name(self, parts: list[str], scopes: list[tuple[str, dict[str, Any]]]) -> str:
        for prefix, scope in reversed(scopes):
            if parts[0] in scope:
                return f"{prefix}.{'.'.join(parts)}" if prefix else ".".join(parts)
        return ".".join(parts)

    def _resolve(self, parts: list[str], res: Result, scopes: list[tuple[str, dict[str, Any]]]) -> Any:
        """先在最内层的列表项作用域里找，找不到再到全局事实里找。"""
        for prefix, scope in reversed(scopes):
            if parts[0] in scope:
                return self._walk(scope, parts, prefix, res)
        return self._walk(self.facts, parts, "", res)

    def _walk(self, cur: Any, parts: list[str], prefix: str, res: Result) -> Any:
        name = prefix
        for p in parts:
            name = f"{name}.{p}" if name else p
            cur, anchor = _unwrap(cur)
            if not isinstance(cur, dict) or p not in cur:
                res.missing.add(prefix + "." + ".".join(parts) if prefix else ".".join(parts))
                return _MISSING
            cur = cur[p]
        val, anchor = _unwrap(cur)
        res.used.add(name)
        if anchor:
            res.anchors.add(anchor)
        if val is None or (isinstance(val, str) and not val.strip()):
            res.missing.add(name)
            return _MISSING
        return val

    # ----- 求值 -----
    def _ev(self, node: ast.AST, res: Result, scopes: list[tuple[str, dict[str, Any]]]) -> Any:
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return [self._ev(e, res, scopes) for e in node.elts]
        if isinstance(node, (ast.Name, ast.Attribute)):
            parts = self._path(node)
            if parts is None:
                raise ExprError("不支持的取值写法")
            if parts == ["true"]:
                return True
            if parts == ["false"]:
                return False
            return self._resolve(parts, res, scopes)
        if isinstance(node, ast.UnaryOp):
            v = self._ev(node.operand, res, scopes)
            if isinstance(node.op, ast.Not):
                if isinstance(v, _Range):
                    return False if (v.lo > 0 or v.hi < 0) else (True if v.lo == 0 and v.hi == 0 else _MISSING)
                return _MISSING if v is _MISSING or v is None else (not v)
            if isinstance(node.op, ast.USub):
                if isinstance(v, _Range):
                    return _Range(-v.hi, -v.lo)
                return _MISSING if v is _MISSING else -v
            raise ExprError("不支持的一元运算")
        if isinstance(node, ast.BoolOp):
            vals = [self._ev(v, res, scopes) for v in node.values]  # 不短路：把所有相关证据都记下来
            known = [bool(v) for v in vals if v is not _MISSING and v is not None]
            unknown = len(known) < len(vals)
            if isinstance(node.op, ast.And):
                if any(v is False for v in known):
                    return False
                return _MISSING if unknown else True
            if any(known):
                return True
            return _MISSING if unknown else False
        if isinstance(node, ast.Compare):
            left_path = self._path(node.left)
            left = self._ev(node.left, res, scopes)
            out: Any = True
            for op, comp in zip(node.ops, node.comparators):
                right_path = self._path(comp)
                right = self._ev(comp, res, scopes)
                if left is _MISSING or right is _MISSING:
                    out = _MISSING
                elif isinstance(left, _Range) or isinstance(right, _Range):
                    verdict = _cmp_range(op, left, right)
                    if verdict is False:
                        return False
                    if verdict is _MISSING:
                        out = _MISSING
                elif (isinstance(left, str) and isinstance(right, (int, float)) and not isinstance(right, bool)) or (
                        isinstance(right, str) and isinstance(left, (int, float)) and not isinstance(left, bool)):
                    out = _MISSING
                    for p in (left_path, right_path):
                        if p:
                            res.missing.add(self._scoped_name(p, scopes))
                else:
                    try:
                        if not _CMP[type(op)](left, right):
                            return False
                    except TypeError:
                        out = _MISSING
                left, left_path = right, right_path
            return out
        if isinstance(node, ast.BinOp) and type(node.op) in _ARITH:
            a, b = self._ev(node.left, res, scopes), self._ev(node.right, res, scopes)
            if a is _MISSING or b is _MISSING:
                return _MISSING
            if isinstance(a, _Range) or isinstance(b, _Range):
                a_lo, a_hi = (a.lo, a.hi) if isinstance(a, _Range) else (a, a)
                b_lo, b_hi = (b.lo, b.hi) if isinstance(b, _Range) else (b, b)
                if isinstance(node.op, ast.Div) and isinstance(b_lo, (int, float)) and isinstance(b_hi, (int, float)) and b_lo <= 0 <= b_hi:
                    return _MISSING
                try:
                    corners = [_ARITH[type(node.op)](x, y) for x in (a_lo, a_hi) for y in (b_lo, b_hi)]
                except (TypeError, ZeroDivisionError):
                    return _MISSING
                lo, hi = min(corners), max(corners)
                return lo if lo == hi else _Range(lo, hi)
            try:
                return _ARITH[type(node.op)](a, b)
            except (TypeError, ZeroDivisionError):
                return _MISSING
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fn = getattr(self, f"_fn_{node.func.id}", None)
            if fn is None:
                raise ExprError(f"未知函数: {node.func.id}")
            return fn(node.args, res, scopes)
        raise ExprError(f"不支持的语法: {ast.dump(node)[:80]}")

    # ----- 函数 -----
    def _probe(self, node: ast.AST, scopes: list[tuple[str, dict[str, Any]]]) -> tuple[Any, Result]:
        tmp = Result(None)
        return self._ev(node, tmp, scopes), tmp

    def _fn_exists(self, args: list[ast.AST], res: Result, scopes: list[tuple[str, dict[str, Any]]]) -> bool:
        parts = self._path(args[0]) or []
        cur: Any = self.facts
        for _, scope in reversed(scopes):
            if parts and parts[0] in scope:
                cur = scope
                break
        for p in parts:
            cur, _ = _unwrap(cur)
            if not isinstance(cur, dict) or p not in cur:
                res.used.add(".".join(parts))
                return False
            cur = cur[p]
        res.used.add(".".join(parts))
        return True

    def _fn_filled(self, args: list[ast.AST], res: Result, scopes: list[tuple[str, dict[str, Any]]]) -> Any:
        """字段是否填了。整份记录都没提供（路径的第一段就不存在）算“缺证据”，不算“没填”。"""
        parts = self._path(args[0]) or []
        in_scope = any(parts and parts[0] in scope for _, scope in scopes)
        item_field = bool(scopes) and len(parts) == 1          # 列表项里的字段：这条记录在，只是这一栏没填
        if parts and not in_scope and not item_field and parts[0] not in self.facts:
            res.missing.add(".".join(parts))
            return _MISSING
        v, tmp = self._probe(args[0], scopes)
        res.used |= tmp.used | tmp.missing
        res.anchors |= tmp.anchors
        if not parts and v is _MISSING:                         # 参数是一次关联查询且没查到：缺证据
            res.missing |= tmp.missing
            return _MISSING
        if isinstance(v, (list, dict)):
            return len(v) > 0
        return v is not _MISSING

    def _items(self, node: ast.AST, res: Result, scopes: list[tuple[str, dict[str, Any]]]) -> tuple[Any, str]:
        parts = self._path(node)
        if parts is None:
            raise ExprError("列表函数的第一个参数必须是路径")
        v = self._resolve(parts, res, scopes)
        return v, ".".join(parts)

    def _fn_count(self, args: list[ast.AST], res: Result, scopes: list[tuple[str, dict[str, Any]]]) -> Any:
        items, name = self._items(args[0], res, scopes)
        if items is _MISSING:
            return _MISSING
        if not isinstance(items, list):
            raise ExprError(f"{name} 不是列表")
        if len(args) == 1:
            return len(items)
        sub = ast.parse(self._str(args[1]), mode="eval").body
        n_true = 0
        n_unknown = 0
        for i, it in enumerate(items):
            v = self._ev(sub, res, scopes + [(f"{name}[{i}]", it)])
            if v is True:
                n_true += 1
            elif v is _MISSING or v is None:
                n_unknown += 1
        return n_true if n_unknown == 0 else _Range(n_true, n_true + n_unknown)

    def _quant(self, args: list[ast.AST], res: Result, scopes: list[tuple[str, dict[str, Any]]], want_all: bool) -> Any:
        items, name = self._items(args[0], res, scopes)
        if items is _MISSING:
            return _MISSING
        if not isinstance(items, list):
            raise ExprError(f"{name} 不是列表")
        if not items:
            res.missing.add(name)
            return _MISSING
        sub = ast.parse(self._str(args[1]), mode="eval").body
        vals = [self._ev(sub, res, scopes + [(f"{name}[{i}]", it)]) for i, it in enumerate(items)]
        known = [bool(v) for v in vals if v is not _MISSING and v is not None]
        unknown = len(known) < len(vals)
        if want_all:
            if any(v is False for v in known):
                return False
            return _MISSING if unknown else True
        if any(known):
            return True
        return _MISSING if unknown else False

    def _fn_all_of(self, args: list[ast.AST], res: Result, scopes: list[tuple[str, dict[str, Any]]]) -> Any:
        return self._quant(args, res, scopes, True)

    def _fn_any_of(self, args: list[ast.AST], res: Result, scopes: list[tuple[str, dict[str, Any]]]) -> Any:
        return self._quant(args, res, scopes, False)

    @staticmethod
    def _str(node: ast.AST) -> str:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        raise ExprError("这里需要一个字符串形式的子表达式")

    def _two_times(self, args: list[ast.AST], res: Result, scopes: list[tuple[str, dict[str, Any]]]):
        a, b = self._ev(args[0], res, scopes), self._ev(args[1], res, scopes)
        if a is _MISSING or b is _MISSING:
            return None
        ta, tb = parse_time(a), parse_time(b)
        if ta is None or tb is None:
            return None
        return ta, tb

    def _fn_minutes_between(self, args: list[ast.AST], res: Result, scopes: list[tuple[str, dict[str, Any]]]) -> Any:
        t = self._two_times(args, res, scopes)
        return _MISSING if t is None else (t[1] - t[0]).total_seconds() / 60

    def _fn_days_between(self, args: list[ast.AST], res: Result, scopes: list[tuple[str, dict[str, Any]]]) -> Any:
        t = self._two_times(args, res, scopes)
        return _MISSING if t is None else (t[1] - t[0]).total_seconds() / 86400

    def _fn_same(self, args: list[ast.AST], res: Result, scopes: list[tuple[str, dict[str, Any]]]) -> Any:
        a, b = self._ev(args[0], res, scopes), self._ev(args[1], res, scopes)
        if a is _MISSING or b is _MISSING:
            return _MISSING
        return _norm(a) == _norm(b)

    def _list(self, node: ast.AST, res: Result, scopes: list[tuple[str, dict[str, Any]]]) -> Any:
        v = self._ev(node, res, scopes)
        if v is _MISSING:
            return _MISSING
        if not isinstance(v, list):
            v = [v]
        return [_norm(_unwrap(x)[0]) for x in v]

    def _fn_subset(self, args: list[ast.AST], res: Result, scopes: list[tuple[str, dict[str, Any]]]) -> Any:
        a, b = self._list(args[0], res, scopes), self._list(args[1], res, scopes)
        if a is _MISSING or b is _MISSING:
            return _MISSING
        return set(a) <= set(b)

    def _fn_disjoint(self, args: list[ast.AST], res: Result, scopes: list[tuple[str, dict[str, Any]]]) -> Any:
        a, b = self._list(args[0], res, scopes), self._list(args[1], res, scopes)
        if a is _MISSING or b is _MISSING:
            return _MISSING
        return not (set(a) & set(b))

    def _fn_contains(self, args: list[ast.AST], res: Result, scopes: list[tuple[str, dict[str, Any]]]) -> Any:
        a = self._list(args[0], res, scopes)
        x = self._ev(args[1], res, scopes)
        if a is _MISSING or x is _MISSING:
            return _MISSING
        return _norm(x) in a

    def _fn_lookup(self, args: list[ast.AST], res: Result, scopes: list[tuple[str, dict[str, Any]]]) -> Any:
        items, name = self._items(args[0], res, scopes)
        key_field = self._str(args[1])
        key = self._ev(args[2], res, scopes)
        value_field = self._str(args[3])
        if items is _MISSING or key is _MISSING:
            return _MISSING
        if not isinstance(items, list):
            raise ExprError(f"{name} 不是列表")
        for i, it in enumerate(items):
            if not isinstance(it, dict) or key_field not in it:
                continue
            if _norm(_unwrap(it[key_field])[0]) == _norm(key):
                path = f"{name}[{i}].{value_field}"
                if value_field not in it:
                    res.missing.add(path)
                    return _MISSING
                val, anchor = _unwrap(it[value_field])
                res.used.add(path)
                if anchor:
                    res.anchors.add(anchor)
                if val is None or (isinstance(val, str) and not val.strip()):
                    res.missing.add(path)
                    return _MISSING
                return val
        res.missing.add(f"{name}[{key_field}={key}].{value_field}")
        return _MISSING

    def _fn_limit(self, args: list[ast.AST], res: Result, scopes: list[tuple[str, dict[str, Any]]]) -> Any:
        table = self._ev(args[0], res, scopes)
        key = self._ev(args[1], res, scopes)
        if table is _MISSING or key is _MISSING:
            return _MISSING
        res.limits.add(f"{table}:{key}")
        v = self.tables.get(table, {}).get(key, _MISSING)
        if v is _MISSING:
            res.missing.add(f"limit:{table}:{key}")
        return v

    def _fn_other_gases_ok(self, args: list[ast.AST], res: Result, scopes: list[tuple[str, dict[str, Any]]]) -> Any:
        from ..assets.forms import UnitError, _number_with_unit, canonical_unit
        req_val, req_tmp = self._probe(args[0], scopes)
        if req_val is _MISSING or req_val is None:
            return True
        raw_list = req_val if isinstance(req_val, list) else [req_val]
        gases = [str(_unwrap(g)[0]).strip() for g in raw_list if _unwrap(g)[0] is not None and str(_unwrap(g)[0]).strip()]
        if not gases:
            return True
        res.used |= req_tmp.used
        res.anchors |= req_tmp.anchors
        readings_path = ".".join(self._path(args[1]) or ["gas", "other_readings"])
        rd_val, rd_tmp = self._probe(args[1], scopes)
        tested_val, tested_tmp = self._probe(ast.parse("gas.other_tested", mode="eval").body, scopes)
        if tested_val is not _MISSING:
            res.used |= tested_tmp.used
            res.anchors |= tested_tmp.anchors
        if rd_val is _MISSING or not isinstance(rd_val, list) or not rd_val:
            res.missing.add(readings_path)
            res.manual_review = True
            return _MISSING
        res.used |= rd_tmp.used
        res.anchors |= rd_tmp.anchors
        exceeded = False
        needs_review = False
        for g_name in gases:
            g_norm = _norm(g_name)
            matched = [(i, row) for i, row in enumerate(rd_val)
                       if isinstance(row, dict) and _norm(_unwrap(row.get("gas"))[0]) == g_norm]
            if not matched:
                res.missing.add(f"{readings_path}[gas={g_name}].value")
                needs_review = True
                continue
            for idx, row in matched:
                raw_v, v_anc = _unwrap(row.get("value"))
                raw_u, u_anc = _unwrap(row.get("unit"))
                res.used.add(f"{readings_path}[{idx}].value")
                if v_anc:
                    res.anchors.add(v_anc)
                if u_anc:
                    res.anchors.add(u_anc)
                num_val: float | int | None = None
                canon_u: str | None = None
                if isinstance(raw_v, (int, float)) and not isinstance(raw_v, bool):
                    num_val = raw_v
                    canon_u = canonical_unit(str(raw_u or ""))
                    if "unit" in row:
                        res.used.add(f"{readings_path}[{idx}].unit")
                elif isinstance(raw_v, str) and raw_v.strip():
                    try:
                        num_val, canon_u = _number_with_unit(raw_v, ("ppm", "mg/m3"), heading=str(raw_u or ""))
                    except (UnitError, ValueError):
                        num_val, canon_u = None, None
                if num_val is None or canon_u not in ("ppm", "mg/m3"):
                    res.missing.add(f"{readings_path}[{idx}].{'unit' if num_val is not None else 'value'}")
                    needs_review = True
                    continue
                table_name = "gas_alarm_ppm" if canon_u == "ppm" else "gas_alarm_mgm3"
                res.limits.add(f"{table_name}:{g_norm}")
                lim = self.tables.get(table_name, {}).get(g_norm, _MISSING)
                if lim is _MISSING:
                    res.missing.add(f"limit:{table_name}:{g_norm}")
                    needs_review = True
                    continue
                if num_val > lim:
                    exceeded = True
        if exceeded:
            return False
        if needs_review:
            res.manual_review = True
            return _MISSING
        return True

    def _fn_reentry_ok(self, args: list[ast.AST], res: Result, scopes: list[tuple[str, dict[str, Any]]]) -> Any:
        reentry_path = ".".join(self._path(args[0]) or ["gas", "reentry"])
        reentry_val, re_tmp = self._probe(args[0], scopes)
        if reentry_val is _MISSING:
            res.missing.add(reentry_path)
            return _MISSING
        res.used |= re_tmp.used
        res.anchors |= re_tmp.anchors
        if not isinstance(reentry_val, list):
            raise ExprError(f"{reentry_path} 不是列表")
        if not reentry_val:
            return False

        pre_times: set[datetime] = set()
        for stage in ("initial", "recheck"):
            st_val, _ = self._probe(ast.parse(f"gas.{stage}", mode="eval").body, scopes)
            if isinstance(st_val, list):
                for r in st_val:
                    if isinstance(r, dict) and (pt := parse_time(_unwrap(r.get("time"))[0])):
                        pre_times.add(pt)
        actual_start_raw, st_tmp = self._probe(ast.parse("entry.actual_start", mode="eval").body, scopes)
        actual_start = parse_time(actual_start_raw) if actual_start_raw is not _MISSING else None
        if actual_start is not None:
            res.used |= st_tmp.used

        has_table = "gas_alarm_ppm" in self.tables
        h2s_lim = self.tables["gas_alarm_ppm"].get("硫化氢", 7) if has_table else 7
        co_lim = self.tables["gas_alarm_ppm"].get("一氧化碳", 25) if has_table else 25
        if has_table:
            res.limits.add("gas_alarm_ppm:硫化氢")
            res.limits.add("gas_alarm_ppm:一氧化碳")

        row_times: list[datetime | None] = []
        missing_any = False
        for idx, row in enumerate(reentry_val):
            if not isinstance(row, dict):
                return False
            verdict = _unwrap(row.get("verdict"))[0]
            if verdict is not None and _norm(verdict) == "不合格":
                res.used.add(f"{reentry_path}[{idx}].verdict")
                return False
            t_raw, t_anc = _unwrap(row.get("time"))
            t_dt = parse_time(t_raw)
            if t_dt is None:
                res.missing.add(f"{reentry_path}[{idx}].time")
                missing_any = True
            else:
                res.used.add(f"{reentry_path}[{idx}].time")
                if t_anc:
                    res.anchors.add(t_anc)
                if t_dt in pre_times or (actual_start is not None and t_dt <= actual_start):
                    return False
            row_times.append(t_dt)
            for g_key, lo, hi in (("O2", 19.5, 23.5), ("LEL", None, 10), ("H2S", None, h2s_lim), ("CO", None, co_lim)):
                gv, g_anc = _unwrap(row.get(g_key))
                if g_anc:
                    res.anchors.add(g_anc)
                if isinstance(gv, (int, float)) and not isinstance(gv, bool):
                    res.used.add(f"{reentry_path}[{idx}].{g_key}")
                    if (lo is not None and gv < lo) or (hi is not None and gv > hi):
                        return False
                else:
                    res.missing.add(f"{reentry_path}[{idx}].{g_key}")
                    missing_any = True

        int_path = ".".join(self._path(args[1]) or ["job", "interruptions"])
        int_val, int_tmp = self._probe(args[1], scopes)
        vent_global, vg_tmp = self._probe(ast.parse("ventilation.reentry", mode="eval").body, scopes)
        if vent_global is not _MISSING:
            res.used |= vg_tmp.used
            res.anchors |= vg_tmp.anchors
        if vent_global is False:
            return False

        if int_val is _MISSING or not isinstance(int_val, list) or not int_val:
            if vent_global is not True:
                res.missing.add("ventilation.reentry")
            res.missing.add("job.interrupted_at")
            return _MISSING

        res.used |= int_tmp.used
        res.anchors |= int_tmp.anchors
        parsed_ints: list[tuple[int, datetime | None, datetime | None, Any]] = []
        for k, item in enumerate(int_val):
            if not isinstance(item, dict):
                res.missing.add(f"{int_path}[{k}].interrupted_at")
                return _MISSING
            ia_raw, ia_anc = _unwrap(item.get("interrupted_at"))
            ra_raw, ra_anc = _unwrap(item.get("reentry_at"))
            vt_raw, vt_anc = _unwrap(item.get("ventilated"))
            for anc in (ia_anc, ra_anc, vt_anc):
                if anc:
                    res.anchors.add(anc)
            ia_dt = parse_time(ia_raw)
            ra_dt = parse_time(ra_raw) if ra_raw is not None else None
            if ia_dt is not None:
                res.used.add(f"{int_path}[{k}].interrupted_at")
                if actual_start is not None and ia_dt < actual_start:
                    return False
            else:
                res.missing.add(f"{int_path}[{k}].interrupted_at")
            if ra_dt is not None:
                res.used.add(f"{int_path}[{k}].reentry_at")
                if ia_dt is not None and ra_dt < ia_dt:
                    return False
            vent_ok = vt_raw if isinstance(vt_raw, bool) else (vent_global if len(int_val) == 1 and isinstance(vent_global, bool) else None)
            if vent_ok is False:
                res.used.add(f"{int_path}[{k}].ventilated" if isinstance(vt_raw, bool) else "ventilation.reentry")
                return False
            if vent_ok is True:
                res.used.add(f"{int_path}[{k}].ventilated" if isinstance(vt_raw, bool) else "ventilation.reentry")
            parsed_ints.append((k, ia_dt, ra_dt, vent_ok))

        if any(ia_dt is None for _, ia_dt, _, _ in parsed_ints):
            missing_any = True
        else:
            first_int = parsed_ints[0][1]
            if first_int is not None and any(t is not None and t < first_int for t in row_times):
                return False
            consumed: set[int] = set()
            for idx_k, (k, ia_dt, ra_dt, _) in enumerate(parsed_ints):
                assert ia_dt is not None
                next_ia = parsed_ints[idx_k + 1][1] if idx_k + 1 < len(parsed_ints) else None
                upper = ra_dt or next_ia
                hits = [i for i, t in enumerate(row_times)
                        if i not in consumed and t is not None and t >= ia_dt and (upper is None or t <= upper)]
                if not hits:
                    if not missing_any:
                        return False
                else:
                    consumed.update(hits)
                if len(parsed_ints) == 1 and ra_dt is not None and any(t is not None and t > ra_dt for t in row_times):
                    return False

        for k, _, _, vent_ok in parsed_ints:
            if vent_ok is not True:
                res.missing.add(f"{int_path}[{k}].ventilated" if len(int_val) > 1 else "ventilation.reentry")
                missing_any = True

        return _MISSING if missing_any else True


def evaluate(expr: str, facts: dict[str, Any], tables: dict[str, dict[str, Any]] | None = None) -> Result:
    return Evaluator(facts, tables).eval(expr)


def validate(expr: str) -> str | None:
    """只做语法与白名单检查，返回错误信息；合法返回 None。用于人工确认前校验候选义务。"""
    try:
        Evaluator({}).eval(expr)
    except ExprError as e:
        return str(e)
    return None
