"""依据材料标题、栏目及单元格读回事实；不使用原 YAML 或大模型。"""
from __future__ import annotations

import argparse
import hashlib
import re
from pathlib import Path

import yaml

from ..store import Store
from .forms import Cell, Form, Table, UnitError, aliases, canonical_unit, convert, field_units, heading_unit, names, norm


def _docx(path: Path) -> Form:
    from docx import Document
    from docx.table import Table as DocTable
    document = Document(path)
    tables, texts, caption = [], [], ""
    for part in document.iter_inner_content():
        if isinstance(part, DocTable):
            index = len(tables) + 1
            rows = [[Cell(c.text, {"table": index, "row": r, "column": col})
                     for col, c in enumerate(row.cells, 1)] for r, row in enumerate(part.rows, 1)]
            tables.append(Table(caption, rows))
        elif part.text.strip():
            texts.append(part.text.strip())
            caption = part.text.strip()
    return Form(texts[0] if texts else "", tables, texts)


def _xlsx(path: Path) -> Form:
    from openpyxl import load_workbook
    book = load_workbook(path, data_only=True)
    tables, texts = [], []
    for sheet in book:
        rows, caption = [], ""
        for row in sheet:
            present = [c for c in row if c.value is not None]
            if len(present) == 1 and present[0].column == 1:
                if rows:
                    tables.append(Table(caption, rows))
                    rows = []
                caption = str(present[0].value)
                texts.append(caption)
            elif present:
                rows.append([Cell(str(c.value) if c.value is not None else "",
                                  {"sheet": sheet.title, "row": c.row, "column": c.column}) for c in row])
        if rows:
            tables.append(Table(caption, rows))
    book.close()
    return Form(texts[0] if texts else "", tables, texts)


def _pdf(path: Path) -> Form:
    import pdfplumber
    tables, texts = [], []
    with pdfplumber.open(path) as document:
        for page_num, page in enumerate(document.pages, 1):
            text = page.extract_text() or ""
            if len(re.sub(r"\s", "", text)) < 15:
                from .scan import read_image
                page_form = read_image(page.to_image(resolution=150).original, page_num)
                tables.extend(page_form.tables)
                texts.extend(page_form.texts)
                continue
            lines = text.splitlines()
            texts.extend(lines)
            found = page.find_tables()
            for index, table in enumerate(found, 1):
                # 表头上最近一行通常为检测阶段等小标题。
                above = page.crop((0, 0, page.width, max(1, table.bbox[1]))).extract_text() or ""
                caption = above.splitlines()[-1] if above else ""
                rows = [[Cell(value or "", {"page": page_num, "table": index,
                         "row": r + 1, "column": c + 1,
                         "bbox": table.rows[r].cells[c]}) for c, value in enumerate(row)]
                        for r, row in enumerate(table.extract())]
                tables.append(Table(caption, rows))
            if not found:
                rows = []
                for row_num, line in enumerate(lines, 1):
                    pair = re.split(r"[:：]", line, maxsplit=1)
                    if len(pair) == 2:
                        rows.append([Cell(t, {"page": page_num, "line": row_num}) for t in pair])
                if rows:
                    tables.append(Table("", rows))
    return Form(texts[0] if texts else "", tables, texts)


def _identify(form: Form) -> str:
    visible = [form.title, *form.texts, *[t.title for t in form.tables]]
    for code, meta in aliases()["materials"].items():
        titles = [norm(t) for t in [meta["title"], *meta.get("aliases", [])]]
        if any(norm(text) in titles for text in visible):
            return code
    # 无标题表格只在特征栏目明显时识别；通用的“编号、签字”不够。
    raw_labels = [c.text for table in form.tables for row in table.rows[:3] for c in row]
    labels = {norm(text) for text in raw_labels}
    scores = {code: sum(norm(spec[0]) in labels for spec in fields.values())
              for code, fields in aliases()["fields"].items()}
    for spec in aliases()["tables"].values():
        code = spec["material"]
        score = sum(any(_column(text, column) for text in raw_labels) for column in spec["columns"].values())
        scores[code] = max(scores.get(code, 0), score)
    ranked = sorted(scores, key=scores.get, reverse=True)
    if scores[ranked[0]] >= 3 and scores[ranked[0]] > scores[ranked[1]]:
        return ranked[0]
    raise ValueError("无法根据标题或特征表头识别材料类型")


def _match(label: str, spec: list) -> bool:
    return norm(label) in [norm(n) for n in names(spec)]


def _column(label: str, spec: list) -> bool:
    if spec[1] in ("number", "gas_number"):
        label = re.split(r"[（(]|[☑□]", label)[0]
        return any(norm(label) == norm(re.split(r"[（(]", name)[0]) for name in names(spec))
    return _match(label, spec)


def _set(facts: dict, path: str, value: dict) -> None:
    parts = path.split(".")
    node = facts
    for index, part in enumerate(parts[:-1]):
        if part.isdecimal():
            while len(node) <= int(part):
                node.append({})
            node = node[int(part)]
        else:
            next_part = parts[index + 1]
            node = node.setdefault(part, [] if next_part.isdecimal() else {})
    if isinstance(node, list):
        raise ValueError("列表字段路径缺少列名")
    node[parts[-1]] = value


def _lookup(facts: dict, path: str) -> dict | None:
    node = facts
    for p in path.split("."):
        if isinstance(node, list):
            node = node[int(p)] if int(p) < len(node) else {}
        else:
            node = node.get(p, {})
    return node or None


class _Parser:
    def __init__(self, job_id: str, store: Store | None):
        self.job_id, self.store = job_id, store
        self.facts: dict = {}
        self.issues: list[dict] = []
        self.seen: dict[str, dict] = {}

    def issue(self, file: Path, reason: str, **extra) -> None:
        self.issues.append({"file": str(file), "reason": reason, **extra})

    def add(self, file: Path, code: str, asset: str, path: str, cell: Cell,
            kind: str, unit: str = "", *, heading: str = "") -> None:
        raw = cell.text + unit
        allowed_units = field_units(path) if kind in ("number", "gas_number") else None
        try:
            value = convert(raw, kind, gas=path.split(".")[-1], heading=heading, allowed_units=allowed_units)
            if kind == "gas_number" and not unit:
                m = re.match(r"^\s*[+-]?(?:\d+(?:\.\d*)?|\.\d+)\s*(.*?)\s*$", cell.text)
                if m and not m[1] and heading:
                    hu = heading_unit(heading)
                    if hu:
                        raw = f"{cell.text.strip()} {hu}"
            allowed = aliases().get("enums", {}).get(path)
            if allowed and value is not None and value not in allowed:
                if path == "job.industry" and isinstance(value, str):
                    from ..reason.scope import canonical_industry
                    canon = canonical_industry(value)
                    if canon in allowed:
                        value = canon
                if value not in allowed:
                    raise ValueError("枚举值不在字段规范允许的范围内")
        except UnitError as exc:
            raw_text = cell.text.strip()
            self.issue(file, f"{path}：{exc}", location=cell.location, raw=raw_text)
            if not raw_text:
                return
            value = raw_text
            raw = raw_text
        except (ValueError, KeyError, OverflowError) as exc:
            self.issue(file, f"{path}：{exc}", location=cell.location, raw=raw)
            return
        loc = cell.location
        position = ".".join(f"{k}={v}" for k, v in loc.items() if k != "bbox")
        # 路径哈希区分同类材料的多个文件；同文件同单元格的派生字段也不冲突。
        anchor = f"{self.job_id}.{code}#{asset.rsplit('.', 1)[-1]}.{position}.{path}"
        leaf = {"v": value, "a": anchor, "c": round(cell.confidence, 6), "raw": raw}
        if self.store:
            self.store.put_anchor(anchor, asset, "ocr_cell" if cell.confidence < 1 else "table_cell",
                                  text=raw, locator=loc | {"field": path})
        old = self.seen.get(path)
        if old:
            if old["v"] == value:
                if old["c"] >= leaf["c"]:
                    return
            else:
                self.issue(file, f"{path}：不同材料中的值不一致", anchors=[old["a"], anchor])
                # 确定性原件优先于低置信扫描副本；同等证据冲突留空。
                if old["c"] == 1 and leaf["c"] < 1:
                    return
                if leaf["c"] != 1 or old["c"] == 1:
                    leaf["v"] = None
        self.seen[path] = leaf
        _set(self.facts, path, leaf)

    def table(self, file: Path, code: str, asset: str, table: Table) -> None:
        config = aliases()
        group = next((g for g in ("context", "rules")
                      if norm(table.title) == norm(config["materials"][g]["title"])), code)
        candidates = {p: s for p, s in config["tables"].items() if s["material"] == code}
        selected = next(((p, s) for p, s in candidates.items()
                         if norm(table.title) in [norm(t) for t in [s["title"], *s.get("aliases", [])]]), None)
        # 台账、培训、演练可直接由列标题识别，气体记录的阶段必须有来源。
        if not selected and code != "gas":
            selected = next(((p, s) for p, s in candidates.items()
                             if any(sum(any(_column(c.text, col) for c in row) for col in s["columns"].values()) >= 2
                                    for row in table.rows[:3])), None)
        if selected:
            self.records(file, code, asset, table, *selected)
            return
        fields = config["fields"].get(group, {})
        for row in table.rows:
            if row and row[0].text == "序号" and any(c.text in ("主要安全防护措施", "验收事项") for c in row):
                continue
            matched = False
            for idx, cell in enumerate(row[:-1]):
                path = next((p for p, s in fields.items() if _match(cell.text, s)), None)
                if path:
                    self.add(file, code, asset, path, row[idx + 1], fields[path][1], heading=cell.text)
                    matched = True
            if not matched and any(c.text.strip() for c in row):
                self.issue(file, "未识别的栏目或不支持的表格布局", raw=" | ".join(c.text for c in row),
                           location=row[0].location)

    def records(self, file: Path, code: str, asset: str, table: Table, path: str, spec: dict) -> None:
        if len(table.rows) == 1 and [c.text for c in table.rows[0]] == ["记录", "无"]:
            self.add(file, code, asset, path, table.rows[0][1], "list")
            return
        columns = {}
        index = 0
        for row in table.rows:
            header = {i: key for i, c in enumerate(row) for key, col in spec["columns"].items() if _column(c.text, col)}
            if len(header) >= 2:
                columns = {i: (key, row[i].text) for i, key in header.items()}
                for i, cell in enumerate(row):
                    if i not in columns and cell.text.strip() and norm(cell.text) != "序号":
                        self.issue(file, "无法识别的明细列标题", raw=cell.text, location=cell.location)
                continue
            if not columns:
                self.issue(file, "明细表缺少可识别的列标题", raw=" | ".join(c.text for c in row))
                continue
            if not any(c.text.strip() for c in row):
                continue
            for i, (key, heading) in columns.items():
                if i >= len(row) or not row[i].text.strip():
                    # 未出现的列/空格不编值；留有问题供复核。
                    self.issue(file, f"{path}[{index}].{key}：栏目未填写")
                    continue
                kind = spec["columns"][key][1]
                self.add(file, code, asset, f"{path}.{index}.{key}", row[i], kind, heading=heading)
            index += 1

    def derive_context(self) -> None:
        for target, source in (("job.date", "permit.planned_start"),
                               ("job.outsourced", "permit.contractor.involved"),
                               ("job.completed", "completion.actual_end"),
                               ("job.activity", "permit.content")):
            if _lookup(self.facts, target):
                continue
            leaf = _lookup(self.facts, source)
            if not leaf or leaf["v"] is None:
                continue
            value = leaf["v"]
            if target == "job.date":
                value = value[:10]
            elif target == "job.completed":
                value = True
            elif target == "job.activity":
                value = [word for word in ("清淤", "涂装", "防水", "防腐", "焊接", "设备检修", "巡检") if word in value]
                if not value:
                    continue
            _set(self.facts, target, leaf | {"v": value})


def parse_job_dir(dir: Path, job_id: str, store: Store | None = None) -> dict:
    """逐文件识别，异常记入 _issues；同置信度的矛盾字段留空。"""
    directory = Path(dir)
    parser = _Parser(job_id, store)
    if not directory.is_dir():
        parser.issue(directory, "材料目录不存在")
    files = sorted((p for p in directory.rglob("*") if p.is_file()),
                   key=lambda p: (p.suffix.lower() not in (".docx", ".xlsx"), str(p))) if directory.is_dir() else []
    if not files and directory.is_dir():
        parser.issue(directory, "材料目录为空")
    for file in files:
        token = hashlib.sha256(str(file.relative_to(directory)).encode("utf-8")).hexdigest()[:12]
        asset = f"{job_id}.material.{token}"
        try:
            digest = hashlib.sha256(file.read_bytes()).hexdigest()
            if store:
                store.put_asset(asset, "job_material", file.name, sha256=digest, path=str(file.resolve()))
            suffix = file.suffix.lower()
            if suffix in (".docx", ".xlsx", ".pdf"):
                form = {".docx": _docx, ".xlsx": _xlsx, ".pdf": _pdf}[suffix](file)
            elif suffix in (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp"):
                from .scan import read_image
                form = read_image(file)
            else:
                raise ValueError("不支持的文件格式")
            code = _identify(form)
            if code == "board":
                # 一张告知牌图片只能证明文件内容，不能证明现场已经安装。
                if store:
                    store.put_anchor(f"{job_id}.board#{token}.content", asset, "image",
                                     text="\n".join(form.texts), locator={"page": 1})
                parser.issue(file, "已识别告知牌；是否在现场设置需由现场记录佐证")
            else:
                for table in form.tables:
                    parser.table(file, code, asset, table)
                if not form.tables:
                    parser.issue(file, "已识别材料标题，但未读出栏目")
        except Exception as exc:
            parser.issue(file, f"解析失败：{type(exc).__name__}：{exc}")
    parser.derive_context()
    parser.facts["_issues"] = parser.issues
    if store:
        store.db.commit()
    return parser.facts


def main() -> None:
    command = argparse.ArgumentParser(description="解析作业材料目录并输出带出处的事实 YAML")
    command.add_argument("dir", type=Path, help="材料文件夹")
    command.add_argument("--job-id", required=True, help="作业标识")
    command.add_argument("--db", type=Path, help="可选 SQLite 资产库")
    args = command.parse_args()
    store = Store(args.db) if args.db else None
    try:
        print(yaml.safe_dump(parse_job_dir(args.dir, args.job_id, store), allow_unicode=True, sort_keys=False))
    finally:
        if store:
            store.close()


if __name__ == "__main__":
    main()
