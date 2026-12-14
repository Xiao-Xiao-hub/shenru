"""只为候选义务建议表达式；静态检查通过也仍需人工确认语义。"""
from __future__ import annotations

import ast
import copy
import json
from typing import Any

from shenru.reason.expr import validate


_ARITY = {
    "exists": (1, 1), "filled": (1, 1), "all_of": (2, 2),
    "any_of": (2, 2), "count": (1, 2), "minutes_between": (2, 2),
    "days_between": (2, 2), "same": (2, 2), "limit": (2, 2),
    "lookup": (4, 4), "subset": (2, 2), "disjoint": (2, 2),
    "contains": (2, 2), "other_gases_ok": (2, 2), "reentry_ok": (2, 2),
}
_TYPES = {"str", "bool", "number", "date", "datetime", "enum", "list"}
_OUTPUT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["applies_when", "check"],
    "properties": {k: {"type": ["string", "null"]} for k in ("applies_when", "check")},
}


def _node(raw: Any) -> dict[str, Any]:
    """把事实规范中的简写与完整字段定义转为统一结构。"""
    if not isinstance(raw, dict):
        return {"type": raw if isinstance(raw, str) and raw in _TYPES else "unknown",
                "desc": "" if raw is None else str(raw)}
    if "type" in raw and isinstance(raw["type"], str):
        out = dict(raw)
        if "item" in raw:
            out["item"] = _node(raw["item"])
        return out
    return {"type": "object", "properties": {k: _node(v) for k, v in raw.items()}}


def _schema_tree(schema: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    tree = _node(schema.get("sections", {}))
    derived: list[str] = []
    gas = tree.get("properties", {}).get("gas", {}).get("properties", {})
    initial = gas.get("initial", {})
    if initial.get("type") == "list" and "item" in initial:
        for name in ("recheck", "during", "reentry", "pre_entry"):
            target = gas.get(name)
            if target is None and name != "pre_entry":
                continue
            if target is not None and (target.get("type") != "list" or "item" in target):
                continue
            gas[name] = dict(target or {"type": "list"}, item=copy.deepcopy(initial["item"]))
            if name == "during":
                gas[name]["item"].get("properties", {}).pop("verdict", None)
            note = f"gas.{name} 的项结构根据事实规范派生自 gas.initial"
            if name == "during":
                note += "，不包含 verdict"
            if name == "pre_entry":
                note += "；由 prepare_facts 取 recheck，否则取 initial"
            derived.append(note)
    return tree, derived


def fact_catalog(schema: dict[str, Any]) -> dict[str, Any]:
    """返回模型可读字段清单；[] 后的字段只能在对应列表项作用域内访问。"""
    tree, derived = _schema_tree(schema)
    fields: list[dict[str, Any]] = []

    def collect(node: dict[str, Any], prefix: str) -> None:
        if prefix:
            entry = {"path": prefix, "type": node["type"]}
            for key in ("desc", "values"):
                if key in node:
                    entry[key] = node[key]
            fields.append(entry)
        for key, child in node.get("properties", {}).items():
            collect(child, f"{prefix}.{key}" if prefix else key)
        if "item" in node:
            collect(node["item"], prefix + "[]")

    collect(tree, "")
    return {"fields": fields, "derived": derived}


def _path(node: ast.AST) -> list[str] | None:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    return [node.id, *reversed(parts)] if isinstance(node, ast.Name) else None


class _Checker:
    """按引擎的最内层优先规则检查字段，完全遍历未求值的子表达式。"""

    def __init__(self, tree: dict[str, Any]) -> None:
        self.tree = tree
        self.syntax: list[str] = []
        self.paths: list[str] = []

    def resolve(self, parts: list[str], scopes: list[dict[str, Any]]) -> dict[str, Any] | None:
        node = self.tree
        for scope in reversed(scopes):
            if parts[0] in scope.get("properties", {}):
                node = scope
                break
        for part in parts:
            node = node.get("properties", {}).get(part)
            if node is None:
                self.paths.append(f"未知或不在当前作用域的事实路径：{'.'.join(parts)}")
                return None
        return node

    def expression(self, expression: str, scopes: list[dict[str, Any]]) -> None:
        if not expression.strip():
            return
        try:
            tree = ast.parse(expression.strip(), mode="eval")
        except SyntaxError as exc:
            self.syntax.append(f"表达式语法错误：{exc.msg}")
            return
        self.visit(tree.body, scopes)

    def visit(self, node: ast.AST, scopes: list[dict[str, Any]]) -> None:
        if isinstance(node, ast.Constant):
            return
        if isinstance(node, (ast.Name, ast.Attribute)):
            parts = _path(node)
            if parts is None:
                self.syntax.append("只支持由字段名组成的点路径")
            elif parts not in (["true"], ["false"]):
                self.resolve(parts, scopes)
            return
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            children = node.elts
        elif isinstance(node, ast.BoolOp):
            children = node.values
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.Not, ast.USub)):
            children = [node.operand]
        elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            children = [node.left, node.right]
        elif isinstance(node, ast.Compare) and all(isinstance(op, (
                ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn)) for op in node.ops):
            children = [node.left, *node.comparators]
        elif isinstance(node, ast.Call):
            self.call(node, scopes)
            return
        else:
            self.syntax.append(f"不支持的表达式语法：{type(node).__name__}")
            return
        for child in children:
            self.visit(child, scopes)

    def call(self, node: ast.Call, scopes: list[dict[str, Any]]) -> None:
        name = node.func.id if isinstance(node.func, ast.Name) else ""
        if name not in _ARITY:
            self.syntax.append(f"未知函数或不支持的调用：{name or ast.unparse(node.func)}")
            return
        lo, hi = _ARITY[name]
        if node.keywords or not lo <= len(node.args) <= hi:
            self.syntax.append(f"{name} 需要 {lo} 至 {hi} 个位置参数")
            return
        args = node.args
        list_functions = {"all_of", "any_of", "count", "lookup"}
        item = None
        if name in list_functions | {"exists", "filled"}:
            parts = _path(args[0])
            if parts is None or parts in (["true"], ["false"]):
                self.syntax.append(f"{name} 的第一个参数必须是事实路径")
            else:
                target = self.resolve(parts, scopes)
                if name in list_functions and target is not None:
                    if target.get("type") != "list":
                        self.paths.append(f"{'.'.join(parts)} 不是列表字段")
                    item = target.get("item")
        else:
            for arg in args:
                self.visit(arg, scopes)
            return
        if name in {"all_of", "any_of", "count"} and len(args) == 2:
            if not isinstance(args[1], ast.Constant) or not isinstance(args[1].value, str):
                self.syntax.append(f"{name} 的子表达式必须是字符串常量")
            elif not args[1].value.strip():
                self.syntax.append(f"{name} 的子表达式不能为空")
            else:
                self.expression(args[1].value, scopes + [item or {}])
        if name == "lookup":
            for arg in (args[1], args[3]):
                if not isinstance(arg, ast.Constant) or not isinstance(arg.value, str):
                    self.syntax.append("lookup 的键字段和取值字段必须是字符串常量")
                elif arg.value not in (item or {}).get("properties", {}):
                    self.paths.append(f"lookup 的列表项字段不存在：{arg.value}")
            self.visit(args[2], scopes)


def validate_expressions(suggestion: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    """先复用 validate，再补齐参数、字符串子表达式和嵌套作用域检查。"""
    tree, _ = _schema_tree(schema)
    syntax_valid, paths_valid = True, True
    errors: list[str] = []
    for field in ("applies_when", "check"):
        checker = _Checker(tree)
        value = suggestion.get(field)
        if value is None:
            continue
        if not isinstance(value, str):
            checker.syntax.append("表达式必须为字符串或 null")
        else:
            try:
                error = validate(value)
                if error:
                    checker.syntax.append(error)
            except (ValueError, TypeError, IndexError, KeyError, ArithmeticError) as exc:
                checker.syntax.append(f"引擎校验失败：{type(exc).__name__}: {exc}")
            checker.expression(value, [])
        syntax_valid &= not checker.syntax
        paths_valid &= not checker.paths
        errors.extend(f"{field}: {error}" for error in dict.fromkeys(checker.syntax + checker.paths))
    return {"syntax_valid": syntax_valid, "paths_valid": paths_valid, "errors": errors}


def suggest_expressions(client: Any, candidate: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    """最多调用两次 chat_json；失败保留每次校验记录并清空表达式。"""
    result: dict[str, Any] = {"applies_when": None, "check": None, "syntax_valid": True,
                              "paths_valid": True, "errors": [], "attempts": [], "skipped": False}
    if candidate.get("verify") == "onsite":
        result["skipped"] = True
        return result
    messages = [
        {"role": "system", "content": (
            "你为待人工确认的义务建议 applies_when 与 check。只能使用提供的事实字段和函数。"
            "不得编造路径；无法表达时写 null，无附加适用条件可写 true。"
            "支持比较、and/or/not、加减乘除及列表常量。"
            "all_of/any_of(列表路径, 字符串子表达式)，count(列表路径[, 字符串子表达式])；"
            "子表达式可用当前项字段，也可访问外层项与全局字段；最内层同名字段优先。"
            "lookup(列表路径, '直接键字段', 键值, '直接取值字段')。"
            "exists/filled(字段路径)，minutes_between/days_between(起点, 终点)，same(a,b)，"
            "limit('阈值表名',键)，subset(a,b)，disjoint(a,b)，contains(a,x)。"
            "字段清单中的 [] 只表示列表项结构，不是表达式语法。"
            "静态检查仅证明表达式可解析与路径合法，不证明义务语义正确。" )},
        {"role": "user", "content": json.dumps({"candidate": {key: candidate.get(key) for key in
            ("text", "parent_titles", "subject", "modality", "condition", "verify")}, "facts": fact_catalog(schema)},
                                                ensure_ascii=False)},
    ]
    for attempt in range(2):
        reply = client.chat_json(messages, json_schema=_OUTPUT_SCHEMA, max_tokens=1200)
        if isinstance(reply, dict):
            expressions = {key: reply.get(key) for key in ("applies_when", "check")}
            report = validate_expressions(expressions, schema)
            if any(key not in reply for key in expressions):
                report["syntax_valid"] = False
                report["errors"].append("回复必须包含 applies_when 和 check")
        else:
            expressions = {"applies_when": None, "check": None}
            report = {"syntax_valid": False, "paths_valid": True, "errors": ["回复必须是 JSON 对象"]}
        result["attempts"].append({"attempt": attempt + 1, **expressions, **report})
        result.update(report)
        if report["syntax_valid"] and report["paths_valid"]:
            result.update(expressions)
            break
        if attempt == 0:
            messages.extend([
                {"role": "assistant", "content": json.dumps(reply, ensure_ascii=False)},
                {"role": "user", "content": "请修正以下错误，只返回两个表达式：" +
                 json.dumps(report["errors"], ensure_ascii=False)},
            ])
    return result
