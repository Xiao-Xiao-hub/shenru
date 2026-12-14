"""把作业事实生成人可阅读的企业表单，不嵌入机器可读的事实副本。"""
from __future__ import annotations

import argparse
from pathlib import Path

import yaml
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from .forms import Cell, Form, Table, MISSING, NOTICE, aliases, cells, display, get, plain


def _signer(facts: dict, path: str) -> str:
    sources = {
        "permit.supervisor_opinion.signed": "permit.supervisor",
        "permit.approver.signed": "permit.approver.name",
        "permit.contractor_approver.signed": "permit.contractor_approver.name",
        "gas.inspector.signed": "gas.inspector.name",
        "entry.supervisor.signed": "permit.supervisor",
        "completion.supervisor.signed": "permit.supervisor",
    }
    if path == "briefing.signed_all":
        return "、".join([plain(get(facts, "briefing.by", "")) or "", *(plain(get(facts, "briefing.attendees", [])) or [])]).strip("、")
    return str(plain(get(facts, sources.get(path, ""), "")) or "")


def _field_table(facts: dict, group: str) -> Table | None:
    rows = []
    for path, spec in aliases()["fields"].get(group, {}).items():
        value = get(facts, path)
        if value is not MISSING:
            rows.append([spec[0], display(value, spec[1], _signer(facts, path))])
    if not rows:
        return None
    return Table(aliases()["materials"][group]["title"], cells(rows))


def _standard_tables(table: Table, code: str) -> list[Table]:
    """附录 D/F/G 的防护措施、确认及验收栏目单独排表。"""
    prefixes = {"permit": "permit.measures.", "entry": "entry.confirm.", "completion": "completion.check."}
    if code not in prefixes:
        return [table]
    labels = {s[0] for path, s in aliases()["fields"][code].items() if path.startswith(prefixes[code])}
    middle = [row for row in table.rows if row[0].text in labels]
    if not middle:
        return [table]
    first = next(i for i, row in enumerate(table.rows) if row[0].text in labels)
    before, after = table.rows[:first], [row for row in table.rows[first:] if row[0].text not in labels]
    title = "主要安全防护措施" if code != "completion" else "验收事项"
    if code in ("entry", "completion"):
        result = "确认结果（是/否/不涉及）" if code == "entry" else "确认结果（□是□否）"
        middle = [*cells([["序号", title, result]]), *[[Cell(str(i)), *row] for i, row in enumerate(middle, 1)]]
    tail = {"permit": "审批及签字", "entry": "作业负责人确认意见", "completion": "作业负责人完工验收意见"}[code]
    return ([Table(table.title, before)] if before else []) + [Table(title, middle)] + ([Table(tail, after)] if after else [])


def _record_table(facts: dict, path: str, spec: dict) -> Table | None:
    values = get(facts, path)
    if values is MISSING:
        return None
    if isinstance(values, dict) and "v" in values:
        values = values["v"]
    if not values:
        return Table(spec["title"], cells([["记录", "无"]]))
    keys = [key for key in spec["columns"] if any(key in row for row in values)]
    headers = ["序号", *[spec["columns"][key][0] for key in keys]]
    for i, key in enumerate(keys, 1):
        if spec["columns"][key][1] == "gas_number":
            mass = all(isinstance(row.get(key), dict) and "mg/m" in row[key].get("raw", "") for row in values)
            headers[i] += "（□ppm ☑mg/m3）" if mass else "（☑ppm □mg/m3）"
    rows = [headers]
    for idx, row in enumerate(values):
        result = [str(idx + 1)]
        for key in keys:
            value = row.get(key, MISSING)
            raw = value.get("raw", "") if isinstance(value, dict) else ""
            result.append("" if value is MISSING else display(value, spec["columns"][key][1], raw=raw))
        rows.append(result)
    return Table(spec["title"], cells(rows))


def _forms(facts: dict) -> dict[str, Form]:
    config = aliases()
    forms = {}
    for code, meta in config["materials"].items():
        if code in ("context", "rules", "board"):
            continue
        tables = []
        if table := _field_table(facts, code):
            tables.extend(_standard_tables(table, code))
        for path, spec in config["tables"].items():
            if spec["material"] == code and (table := _record_table(facts, path, spec)):
                tables.append(table)
        if tables:
            forms[code] = Form(meta["title"], tables)
    # 制度和情境是显式可见的附表；缺主表时单独成册，不制造缺失材料。
    for group, preferred in (("rules", "ledger"), ("context", "site")):
        table = _field_table(facts, group)
        if table:
            if preferred in forms:
                forms[preferred].tables.append(table)
            else:
                forms[group] = Form(config["materials"][group]["title"], [table])
    return forms


def _docx(form: Form, target: Path) -> None:
    doc = Document()
    section = doc.sections[0]
    section.top_margin = section.bottom_margin = Cm(1.5)
    section.left_margin = section.right_margin = Cm(1.5)
    if form.title == "气体检测记录表":
        section.page_width, section.page_height = Cm(29.7), Cm(21)
    style = doc.styles["Normal"]
    style.font.name = "宋体"
    style.element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")
    style.font.size = Pt(10)
    style.paragraph_format.space_after = Pt(3)
    footer = section.footer.paragraphs[0]
    footer.text = NOTICE
    footer.runs[0].font.size = Pt(8)
    doc.add_heading(form.title, 0)
    for source in form.tables:
        doc.add_heading(source.title, 2)
        table = doc.add_table(rows=0, cols=max(len(row) for row in source.rows))
        table.style = "Table Grid"
        for row in source.rows:
            dest = table.add_row()
            props = dest._tr.get_or_add_trPr()
            props.append(OxmlElement("w:cantSplit"))
            for cell, value in zip(dest.cells, row):
                cell.text = value.text
        if len(source.rows[0]) > 2:
            table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    doc.save(target)


def _xlsx(form: Form, target: Path) -> None:
    book = Workbook()
    book.remove(book.active)
    thin = Side(style="thin", color="666666")
    for idx, table in enumerate(form.tables, 1):
        sheet = book.create_sheet(f"{idx}-{table.title}"[:31])
        sheet.append([form.title])
        sheet.append([table.title])
        for row in table.rows:
            sheet.append([value.text for value in row])
        for row in sheet.iter_rows(min_row=3):
            for cell in row:
                cell.font = Font(name="宋体", size=11)
                cell.alignment = Alignment(vertical="center", wrap_text=True)
                cell.border = Border(left=thin, right=thin, top=thin, bottom=thin)
            widths = [sum(1 if ch.isascii() else 2 for ch in str(cell.value or "")) for cell in row]
            sheet.row_dimensions[row[0].row].height = max(32, 16 * ((max(widths) + 33) // 34) + 10)
        for row_num in (1, 2):
            sheet.cell(row_num, 1).font = Font(name="宋体", size=14, bold=True)
            sheet.cell(row_num, 1).fill = PatternFill("solid", fgColor="E8EDF2")
        for column in sheet.columns:
            sheet.column_dimensions[column[0].column_letter].width = 36
        sheet.freeze_panes = "B4"
        sheet.oddFooter.center.text = NOTICE
        sheet.oddFooter.center.size = 8
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.page_setup.fitToWidth = 1
    book.save(target)


def render_job(facts: dict, out_dir: Path, job_id: str,
               formats: tuple[str, ...] = ("docx", "xlsx"), scan: bool = False) -> list[Path]:
    """按存在的材料输出文件；formats 筛选输出格式，scan 额外生成照片。"""
    if set(formats) - {"docx", "xlsx"}:
        raise ValueError("formats 仅支持 docx、xlsx")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    forms = _forms(facts)
    outputs = []
    for code, form in forms.items():
        fmt = aliases()["materials"][code]["format"]
        if fmt in formats:
            target = out_dir / f"{form.title}.{fmt}"
            if target.exists():
                raise FileExistsError(f"保留已有材料，不能覆盖：{target}")
            (_docx if fmt == "docx" else _xlsx)(form, target)
            outputs.append(target)
    if scan:
        from .scan import render_scan, render_board
        for code in ("permit", "gas", "entry"):
            if code in forms:
                outputs.extend(render_scan(forms[code], out_dir))
        if plain(get(facts, "site.board", False)) is True:
            outputs.append(render_board(out_dir))
    return outputs


def main() -> None:
    parser = argparse.ArgumentParser(description="从作业事实 YAML 生成演示材料")
    parser.add_argument("facts", type=Path, help="事实 YAML 文件")
    parser.add_argument("out_dir", type=Path, help="材料输出目录")
    parser.add_argument("--scan", action="store_true", help="额外生成扫描图片")
    args = parser.parse_args()
    source = yaml.safe_load(args.facts.read_text(encoding="utf-8"))
    outputs = render_job(source.get("facts", source), args.out_dir, source.get("job_id", args.facts.stem), scan=args.scan)
    for path in outputs:
        print(path)


if __name__ == "__main__":
    main()
