"""真实文档往返、独立表单及 OCR 测量；解析器只接收材料目录。"""
from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import yaml
from docx import Document

from conftest import SEED
from shenru.assets.forms import plain
from shenru.assets.jobparse import parse_job_dir
from shenru.assets.render import render_job
from shenru.reason.check import check_job
from shenru.store import Store


def sample() -> dict:
    return yaml.safe_load((SEED / "sample_jobs/sewage-ok.yaml").read_text(encoding="utf-8"))["facts"]


def values(parsed: dict) -> dict:
    return plain({k: v for k, v in parsed.items() if not k.startswith("_")})


def leaves(value, path="") -> dict:
    value = plain(value)
    if isinstance(value, dict):
        return {key: leaf for k, v in value.items() for key, leaf in leaves(v, f"{path}.{k}".strip(".")).items()}
    if isinstance(value, list) and value and isinstance(value[0], dict):
        return {key: leaf for k, v in enumerate(value) for key, leaf in leaves(v, f"{path}.{k}").items()}
    return {path: value}


def leaf_records(value):
    if isinstance(value, dict):
        if "v" in value:
            yield value
        else:
            for k, v in value.items():
                if not k.startswith("_"):
                    yield from leaf_records(v)
    elif isinstance(value, list):
        for v in value:
            yield from leaf_records(v)


def missing_material(f):
    del f["risk"]


def unchecked(f):
    f["permit"]["measures"]["trained"] = False


def missing_signature(f):
    f["permit"]["approver"]["signed"] = False


def excessive_gas(f):
    f["gas"]["recheck"][2]["H2S"] = 12


def mass_units(f):
    for rows in (f["gas"]["initial"], f["gas"]["recheck"], f["gas"]["during"]):
        for row in rows:
            row["H2S"] = {"v": 7, "raw": "10 mg/m3"}
            row["CO"] = {"v": 25, "raw": "30 mg/m3"}


def reversed_time(f):
    f["permit"]["approver"]["time"] = "2026-06-03 09:40"


def attendant_operator(f):
    f["permit"]["operators"].append("李卫东")


def mismatched_space(f):
    f["gas"]["space_name"] = "2号厌氧池"


def expired_training(f):
    f["training"]["records"][2]["date"] = "2025-04-01"


def mismatched_number(f):
    f["entry"]["no"] = "YXKJ-2026-999"


VARIANTS = [missing_material, unchecked, missing_signature, excessive_gas, mass_units,
            reversed_time, attendant_operator, mismatched_space, expired_training, mismatched_number]


def test_roundtrip_and_registered_anchors(tmp_path):
    original = sample()
    paths = render_job(original, tmp_path, "往返")
    assert len(paths) == 11
    assert {p.suffix for p in paths} == {".xlsx", ".docx"}
    for index, path in enumerate(paths):
        path.rename(path.with_name(f"材料-{index:02}{path.suffix}"))
    store = Store()
    parsed = parse_job_dir(tmp_path, "往返", store)
    assert parsed["_issues"] == []
    assert values(parsed) == plain(original)
    assert len(list(store.db.execute("SELECT * FROM assets"))) == len(paths)
    for leaf in leaf_records(parsed):
        assert set(leaf) == {"v", "a", "c", "raw"}
        assert leaf["c"] == 1.0
        anchor = store.get_anchor(leaf["a"])
        assert anchor["text"] == leaf["raw"] and anchor["locator"]
        asset = store.get_asset(anchor["asset_id"])
        assert asset["kind"] == "job_material" and len(asset["sha256"]) == 64
        assert Path(asset["path"]).is_file()


@pytest.mark.parametrize("mutate", VARIANTS, ids=[fn.__name__ for fn in VARIANTS])
def test_variants_roundtrip_and_obligations(tmp_path, kg, mutate):
    original = sample()
    mutate(original)
    files = render_job(original, tmp_path, "变体")
    if mutate is missing_material:
        assert not any("风险评估记录" in p.name for p in files)
    parsed = parse_job_dir(tmp_path, "变体")
    assert parsed["_issues"] == []
    assert values(parsed) == plain(original)
    if mutate is mass_units:
        assert parsed["gas"]["recheck"][0]["H2S"]["raw"] == "10 mg/m3"
    kg.put_job("直接", "permit_check", "", {}, original)
    kg.put_job("解析", "permit_check", "", {}, parsed)
    before, after = check_job(kg, "直接"), check_job(kg, "解析")
    assert before["decision"] == after["decision"]
    assert {r["obligation"]: r["status"] for r in before["results"]} == {
        r["obligation"]: r["status"] for r in after["results"]}


def test_renamed_files_and_independent_alias_form(tmp_path):
    document = Document()
    document.add_heading("有限空间作业许可证", 0)
    table = document.add_table(rows=0, cols=2)
    for label, value in [("许可证编号", "独立-09"), ("空间名称", "储罐甲"),
                         ("计划开始时间", "2026年6月3日 9时20分"), ("是否发包", "□是 ☑否"),
                         ("工作内容", "设备检修与焊接"), ("审批人", "张三")]:
        row = table.add_row().cells
        row[0].text, row[1].text = label, value
    document.save(tmp_path / "随机名称.docx")
    parsed = parse_job_dir(tmp_path, "外部")
    assert parsed["_issues"] == []
    p = values(parsed)
    assert p["permit"]["no"] == "独立-09"
    assert p["job"] == {"date": "2026-06-03", "outsourced": False, "activity": ["焊接", "设备检修"]}
    assert "industry" not in p["job"] and "completed" not in p["job"]


def test_external_gas_units_from_heading(tmp_path):
    doc = Document()
    doc.add_heading("气体检测记录表", 0)
    doc.add_heading("初始检测", 2)
    table = doc.add_table(rows=0, cols=5)
    for values_ in [["检测点", "检测时间", "氧气（%VOL）", "硫化氢（□ppm ☑mg/m3）", "一氧化碳（□ppm ☑mg/m3）"],
                    ["上", "2026年6月3日 9时20分", "20.9", "10", "30"]]:
        for cell, value in zip(table.add_row().cells, values_):
            cell.text = value
    doc.save(tmp_path / "非生成器文档.docx")
    parsed = parse_job_dir(tmp_path, "质量浓度")
    assert parsed["_issues"] == []
    row = parsed["gas"]["initial"][0]
    assert row["H2S"]["v"] == 7 and row["CO"]["v"] == 25
    assert row["H2S"]["raw"] == "10 mg/m3"
    # 两个单位同时勾选时不能挑选其中一个来换算，保留原文、不再产出数值。
    table.cell(0, 3).text = "硫化氢（☑ppm ☑mg/m3）"
    doc.save(tmp_path / "非生成器文档.docx")
    ambiguous = parse_job_dir(tmp_path, "单位冲突")
    assert ambiguous["gas"]["initial"][0]["H2S"]["v"] == "10"
    assert ambiguous["gas"]["initial"][0]["H2S"]["raw"] == "10"
    assert any("多选" in issue["reason"] for issue in ambiguous["_issues"])


def test_gas_unit_whitelist_preserves_raw_and_requires_supplement(tmp_path, kg):
    from shenru.api import Service
    from shenru.assets.forms import UnitError, number

    # bare number() 不再静默剥离单位返回裸数
    with pytest.raises(UnitError):
        number("2 %VOL")
    assert number("2 %LEL", ["%LEL"]) == 2
    with pytest.raises(UnitError):
        number("2 %VOL", ["%LEL"])
    with pytest.raises(UnitError):
        number("2", ["%LEL"])

    # 同一数字不同单位：LEL 栏写 "2 %LEL" -> 可作业；写 "2 %VOL" 或缺单位写 "2" -> 保留原文、标“需补证”
    def run_gas_doc(headers: list[str], cells_row: list[str], tag: str):
        base = sample()
        base.pop("gas", None)
        d = tmp_path / tag
        render_job(base, d, tag)
        doc = Document()
        doc.add_heading("气体检测记录表", 0)
        table_meta = doc.add_table(rows=0, cols=2)
        for k, v in [("有限空间名称", "1号污水调节池"), ("检测人员", "李卫东"), ("检测人员（签字）", "签字：李卫东")]:
            r = table_meta.add_row().cells
            r[0].text, r[1].text = k, v
        doc.add_heading("作业前再次气体检测", 2)
        t_re = doc.add_table(rows=0, cols=len(headers))
        for r_vals in [headers, cells_row,
                       ["中", "2026年6月3日 9时12分", *cells_row[2:]],
                       ["下", "2026年6月3日 9时14分", *cells_row[2:]]]:
            for c, val in zip(t_re.add_row().cells, r_vals):
                c.text = val
        doc.add_heading("作业前初始气体检测", 2)
        t_in = doc.add_table(rows=0, cols=len(headers))
        for r_vals in [headers,
                       ["上", "2026年6月3日 8时32分", "20.6 %VOL" if "%VOL" not in headers[2] else "20.6", "0 %LEL" if "%LEL" not in headers[3] else "0", "3 ppm", "2 ppm", "不合格"],
                       ["中", "2026年6月3日 8时34分", "20.1 %VOL" if "%VOL" not in headers[2] else "20.1", "1 %LEL" if "%LEL" not in headers[3] else "1", "9 ppm", "3 ppm", "不合格"],
                       ["下", "2026年6月3日 8时36分", "19.2 %VOL" if "%VOL" not in headers[2] else "19.2", "2 %LEL" if "%LEL" not in headers[3] else "2", "15 ppm", "4 ppm", "不合格"]]:
            for c, val in zip(t_in.add_row().cells, r_vals):
                c.text = val
        doc.add_heading("作业中气体检测", 2)
        t_du = doc.add_table(rows=0, cols=6)
        for r_vals in [["检测位置", "检测时间", "氧气（%VOL）", "可燃性气体（%LEL）", "硫化氢（☑ppm □mg/m3）", "一氧化碳（☑ppm □mg/m3）"],
                       *[["作业面", f"2026年6月3日 {h}时{m:02d}分", "20.7", "0", "1", "0"]
                         for h, m in [(9, 35), (9, 50), (10, 5), (10, 20), (10, 35), (10, 50)]]]:
            for c, val in zip(t_du.add_row().cells, r_vals):
                c.text = val
        doc.save(d / "气体检测记录表.docx")
        parsed = parse_job_dir(d, tag, kg)
        kg.put_job(tag, "permit_check", tag, {}, parsed)
        return parsed, Service(kg).job_check(tag)

    # 1) 正常 %LEL（读数 2 %LEL <= 10 %LEL）：可作业
    p_ok, r_ok = run_gas_doc(
        ["检测位置", "检测时间", "氧气（%VOL）", "可燃性气体", "硫化氢", "一氧化碳", "作业环境判定"],
        ["上", "2026年6月3日 9时10分", "20.8", "2 %LEL", "1 ppm", "0 ppm", "合格"],
        "LEL合规",
    )
    assert p_ok["gas"]["recheck"][0]["LEL"]["v"] == 2
    assert r_ok["结论"] == "可作业"

    # 2) 同一数字 2，单位写成 %VOL（体积分数 2% 甲烷约合 40% LEL）：保留原文 "2 %VOL"，判“需补证”而非“可作业”
    p_vol, r_vol = run_gas_doc(
        ["检测位置", "检测时间", "氧气（%VOL）", "可燃性气体（%LEL）", "硫化氢", "一氧化碳", "作业环境判定"],
        ["上", "2026年6月3日 9时10分", "20.8", "2 %VOL", "1 ppm", "0 ppm", "合格"],
        "LEL错写VOL",
    )
    assert p_vol["gas"]["recheck"][0]["LEL"]["v"] == "2 %VOL"
    assert p_vol["gas"]["recheck"][0]["LEL"]["raw"] == "2 %VOL"
    assert any("LEL" in x["reason"] and "不匹配" in x["reason"] for x in p_vol["_issues"])
    assert r_vol["结论"] == "需补证"
    lel_finding = next(f for f in r_vol["明细"] if f["义务"].endswith("5.9.1.b"))
    assert lel_finding["核对到的事实"]["gas.pre_entry[0].LEL"] == "2 %VOL"

    # 3) 氧气栏缺少单位（表头只写“氧气”、格内只写“20.8”）：保留原文 "20.8"，判“需补证”
    p_o2, r_o2 = run_gas_doc(
        ["检测位置", "检测时间", "氧气", "可燃性气体（%LEL）", "硫化氢", "一氧化碳", "作业环境判定"],
        ["上", "2026年6月3日 9时10分", "20.8", "2", "1 ppm", "0 ppm", "合格"],
        "O2缺单位",
    )
    assert p_o2["gas"]["recheck"][0]["O2"]["v"] == "20.8"
    assert r_o2["结论"] == "需补证"

    # 4) 同一数字 8 在硫化氢栏：8 mg/m3（=5.6 ppm）可作业，8 ppm 不得作业，8 %LEL 需补证
    _, r_mg = run_gas_doc(
        ["检测位置", "检测时间", "氧气（%VOL）", "可燃性气体（%LEL）", "硫化氢", "一氧化碳", "作业环境判定"],
        ["上", "2026年6月3日 9时10分", "20.8", "0", "8 mg/m3", "0 ppm", "合格"],
        "H2S质量浓度8",
    )
    _, r_ppm = run_gas_doc(
        ["检测位置", "检测时间", "氧气（%VOL）", "可燃性气体（%LEL）", "硫化氢", "一氧化碳", "作业环境判定"],
        ["上", "2026年6月3日 9时10分", "20.8", "0", "8 ppm", "0 ppm", "合格"],
        "H2S体积比8",
    )
    _, r_bad_u = run_gas_doc(
        ["检测位置", "检测时间", "氧气（%VOL）", "可燃性气体（%LEL）", "硫化氢", "一氧化碳", "作业环境判定"],
        ["上", "2026年6月3日 9时10分", "20.8", "0", "8 %LEL", "0 ppm", "合格"],
        "H2S错单位8",
    )
    assert (r_mg["结论"], r_ppm["结论"], r_bad_u["结论"]) == ("可作业", "不得作业", "需补证")


def test_xlsx_identified_by_headers_without_title(tmp_path):
    from openpyxl import Workbook
    book = Workbook()
    book.active.append(["序号", "空间名称", "所在位置", "主要危险因素"])
    book.active.append([1, "储罐甲", "车间东侧", "缺氧窒息"])
    book.save(tmp_path / "随机.xlsx")
    result = parse_job_dir(tmp_path, "表头")
    assert result["_issues"] == []
    assert values(result) == {"ledger": {"entries": [{"name": "储罐甲", "location": "车间东侧", "hazards": "缺氧窒息"}]}}


def test_empty_unknown_corrupt_and_unreadable_fields(tmp_path):
    assert parse_job_dir(tmp_path, "空")["_issues"]
    (tmp_path / "损坏.docx").write_bytes(b"broken")
    (tmp_path / "其他.txt").write_text("无法识别的材料", encoding="utf-8")
    doc = Document()
    doc.add_heading("有限空间作业审批表", 0)
    table = doc.add_table(rows=0, cols=2)
    for label, value in [("计划开始时间", "明早"), ("涉及发包", "☑是 ☑否"), ("监护人", "")]:
        row = table.add_row().cells
        row[0].text, row[1].text = label, value
    doc.save(tmp_path / "读不出.docx")
    store = Store()
    result = parse_job_dir(tmp_path, "异常", store)
    assert len(result["_issues"]) == 5
    assert values(result) == {}
    assert store.db.execute("SELECT COUNT(*) FROM assets").fetchone()[0] == 3


def test_invalid_enum_is_reported_instead_of_entering_facts(tmp_path):
    doc = Document()
    doc.add_heading("作业情境登记", 0)
    table = doc.add_table(rows=0, cols=2)
    for label, value in [("行业", "不存在的行业"), ("人员进入方向", "朝下")]:
        row = table.add_row().cells
        row[0].text, row[1].text = label, value
    doc.save(tmp_path / "情境.docx")
    result = parse_job_dir(tmp_path, "枚举")
    assert values(result) == {}
    assert len(result["_issues"]) == 2
    assert all("枚举值" in issue["reason"] for issue in result["_issues"])


def test_outsourced_and_optional_fields(tmp_path):
    facts = sample()
    facts["job"]["outsourced"] = True
    facts["permit"]["contractor"] = {"involved": True, "name": "某食品有限公司"}
    facts["permit"]["contractor_approver"] = {"name": "钱某", "approved": True, "signed": False, "time": "2026-06-03 08:10"}
    facts["contract"] = {"review_record": True, "agreement": {"exists": True, "duties_normal": True, "duties_emergency": False}, "site_inspection": False}
    facts["risk"]["other_gases"] = []
    facts["entry"]["confirm"]["isolated"] = "不涉及"
    facts["equipment"]["explosion_proof"] = False
    facts["gas"]["reentry"] = [copy.deepcopy(facts["gas"]["recheck"][0])]
    files = render_job(facts, tmp_path, "发包")
    assert any(p.name == "发包管理材料.docx" for p in files)
    parsed = parse_job_dir(tmp_path, "发包")
    assert parsed["_issues"] == []
    assert values(parsed) == plain(facts)


def test_missing_site_and_ledger_do_not_fabricate_material(tmp_path):
    facts = sample()
    del facts["ledger"], facts["site"]
    files = render_job(facts, tmp_path, "缺失")
    assert not any("有限空间管理台账" in p.name for p in files)
    parsed = parse_job_dir(tmp_path, "缺失")
    assert parsed["_issues"] == []
    assert values(parsed) == plain(facts)


def test_conflicting_documents_have_distinct_anchors(tmp_path):
    for folder, name in (("甲", "王甲"), ("乙", "王乙")):
        render_job({"permit": {"attendant": name}}, tmp_path / folder, "冲突")
    store = Store()
    parsed = parse_job_dir(tmp_path, "冲突", store)
    assert parsed["permit"]["attendant"]["v"] is None
    assert len(parsed["_issues"]) == 1
    assert len(parsed["_issues"][0]["anchors"]) == 2
    assert store.db.execute("SELECT COUNT(*) FROM anchors").fetchone()[0] == 2


def test_text_pdf_table(tmp_path):
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen.canvas import Canvas
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = Canvas(str(tmp_path / "文字材料.pdf"))
    pdf.setFont("STSong-Light", 18)
    pdf.drawString(50, 780, "有限空间作业审批表")
    pdf.setFont("STSong-Light", 12)
    rows = [("编号", "PDF-01"), ("有限空间名称", "测试储罐"), ("监护人", "张三")]
    for i, (label, value) in enumerate(rows):
        y = 720 - i * 40
        pdf.rect(50, y - 10, 180, 40)
        pdf.rect(230, y - 10, 260, 40)
        pdf.drawString(60, y + 5, label)
        pdf.drawString(240, y + 5, value)
    pdf.save()
    store = Store()
    result = parse_job_dir(tmp_path, "文字PDF", store)
    assert result["_issues"] == []
    assert values(result)["permit"] == {"no": "PDF-01", "space_name": "测试储罐", "attendant": "张三"}
    assert all(store.get_anchor(leaf["a"])["locator"]["bbox"] for leaf in leaf_records(result))


def test_cli_and_wrapped_facts(tmp_path):
    facts = {"permit": {"no": {"v": "命令行-1", "a": "原锚点"},
                         "operators": {"v": ["张三", "李四"]}},
             "briefing": {"by": {"v": "王五"}, "attendees": {"v": ["张三", "李四"]}, "signed_all": {"v": True}},
             "risk": {"hazards": {"v": []}}}
    source = tmp_path / "输入.yaml"
    source.write_text(yaml.safe_dump({"job_id": "命令行", "facts": facts}, allow_unicode=True), encoding="utf-8")
    directory = tmp_path / "材料"
    env = os.environ | {"PYTHONUTF8": "1"}
    subprocess.run([sys.executable, "-m", "shenru.assets.render", str(source), str(directory)],
                   check=True, capture_output=True, text=True, encoding="utf-8", env=env)
    output = subprocess.run([sys.executable, "-m", "shenru.assets.jobparse", str(directory),
                             "--job-id", "命令行", "--db", str(tmp_path / "资产.db")],
                            check=True, capture_output=True, text=True, encoding="utf-8", env=env)
    parsed = yaml.safe_load(output.stdout)
    assert parsed["_issues"] == []
    assert values(parsed) == plain(facts)
    assert all(leaf["a"] != "原锚点" for leaf in leaf_records(parsed))


@pytest.mark.ocr
def test_scan_accuracy_and_resources(tmp_path, monkeypatch):
    pytest.importorskip("rapidocr_onnxruntime")
    import psutil
    original = sample()
    original["permit"]["measures"]["trained"] = False
    original["permit"]["approver"]["signed"] = False
    original["entry"]["confirm"]["cleaned"] = "不涉及"
    generated = render_job(original, tmp_path / "生成", "扫描", scan=True)
    scan_dir = tmp_path / "仅图片"
    scan_dir.mkdir()
    for idx, file in enumerate(p for p in generated if p.suffix == ".jpg" and "告知牌" not in p.name):
        shutil.copyfile(file, scan_dir / f"随机-{idx}.jpg")
    expected = leaves({k: original[k] for k in ("permit", "gas", "entry")})
    import socket
    def no_network(*args, **kwargs):
        raise AssertionError("OCR 运行期间不允许依赖网络")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    from shenru.assets import scan
    read_image, image_timings = scan.read_image, []
    def timed_read(source, page=1):
        started = time.perf_counter()
        result = read_image(source, page)
        seconds = round(time.perf_counter() - started, 3)
        image_timings.append({"图片": Path(source).name, "秒": seconds})
        print(f"\n图片识别完成：{Path(source).name}，耗时 {seconds} 秒", flush=True)
        return result
    monkeypatch.setattr(scan, "read_image", timed_read)
    process = psutil.Process()
    start_rss, peaks = process.memory_info().rss, []
    stop = threading.Event()
    def measure():
        while not stop.wait(0.02):
            peaks.append(process.memory_info().rss)
    thread = threading.Thread(target=measure)
    thread.start()
    started = time.perf_counter()
    try:
        store = Store()
        parsed = parse_job_dir(scan_dir, "扫描", store)
    finally:
        elapsed = time.perf_counter() - started
        stop.set()
        thread.join()
    got = leaves(values(parsed))
    correct = sum(got.get(k) == v for k, v in expected.items())
    result = {"字段总数": len(expected), "正确字段": correct, "正确率": correct / len(expected),
              "耗时秒": round(elapsed, 3), "起始RSS_MiB": round(start_rss / 2**20, 2),
              "峰值RSS_MiB": round(max(peaks or [start_rss]) / 2**20, 2),
              "问题数": len(parsed["_issues"]),
              "图片耗时": image_timings,
              "问题": parsed["_issues"],
              "错误字段": {k: {"期望": v, "实际": got.get(k)} for k, v in expected.items() if got.get(k) != v}}
    print("\n扫描实测：" + json.dumps(result, ensure_ascii=False))
    (tmp_path / "扫描实测.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    # 实测基准见文档；保留 2 个百分点的环境浮动空间。
    assert result["正确率"] >= 116 / 117 - 0.02
    assert values(parsed)["permit"]["measures"]["trained"] is False
    assert values(parsed)["permit"]["approver"]["signed"] is False
    assert values(parsed)["entry"]["confirm"]["cleaned"] == "不涉及"
    for leaf in leaf_records(parsed):
        assert 0 < leaf["c"] < 1
        assert store.get_anchor(leaf["a"])["locator"]["bbox"]


@pytest.mark.ocr
def test_scanned_pdf(tmp_path):
    pytest.importorskip("rapidocr_onnxruntime")
    from PIL import Image
    generated = render_job({"permit": {"no": "PDF-02", "attendant": "张三", "contractor": {"involved": False}}},
                           tmp_path / "生成", "扫描PDF", scan=True)
    directory = tmp_path / "仅PDF"
    directory.mkdir()
    picture = next(p for p in generated if p.suffix == ".jpg")
    with Image.open(picture) as image:
        image.save(directory / "随机.pdf", "PDF", resolution=150)
    result = parse_job_dir(directory, "扫描PDF")
    assert result["_issues"] == []
    assert values(result)["permit"] == {"no": "PDF-02", "attendant": "张三", "contractor": {"involved": False}}


def test_agent_can_ingest_a_material_folder_and_then_check_it(tmp_path):
    """智能体侧的入口：给一个材料文件夹名 → 读文件、登记作业 → 核查；不能读根目录之外的文件夹。"""
    import yaml
    from shenru.api import Service
    from shenru.assets.render import render_job
    from shenru.build import build
    from shenru.store import Store

    root = Path(__file__).resolve().parents[1]
    facts = yaml.safe_load((root / "data/seed/sample_jobs/sewage-ok.yaml").read_text(encoding="utf-8"))
    facts = facts.get("facts", facts)
    render_job(facts, tmp_path / "jobs" / "污水池清淤-0603", "J-1")
    store = Store()
    build(store, root / "data/seed", root / "tests/_no_raw")
    svc = Service(store, materials_root=str(tmp_path / "jobs"))
    r = svc.job_ingest_files("J-1", "污水池清淤", "污水池清淤-0603")
    assert r["已登记"] and r["读出的栏目数"] > 150 and not r["读不出或互相矛盾的地方"]
    assert len(r["材料文件"]) == 11
    assert svc.job_check("J-1")["结论"] == "可作业"
    assert "错误" in svc.job_ingest_files("J-2", "x", "../..")
    assert "污水池清淤-0603" in svc.job_ingest_files("J-2", "x", "不存在")["可用的文件夹"]


def test_r16_negative_and_uncertain_signature_markers(tmp_path, kg):
    from shenru.api import Service
    from shenru.assets.forms import convert

    for neg in ("签字：", "签字：未签字", "签字：未签", "签字：（未签字）", "签字：无", "签字：空白", "签字：—", "签字：/"):
        assert convert(neg, "sign") is False
    for pending in ("签字：待签", "签字：待补签", "签字：无法辨认", "签字：？"):
        with pytest.raises(ValueError):
            convert(pending, "sign")
    assert convert("签字：王建国", "sign") is True
    assert convert("签字：已签（姓名未提供）", "sign") is True

    # 审批表写“签字：未签字” → 解析为 False，判定“不得作业”而非“可作业”
    d_no = tmp_path / "未签字"
    render_job(sample(), d_no, "R16-NO")
    doc = Document(d_no / "有限空间作业审批表.docx")
    for tbl in doc.tables:
        for row in tbl.rows:
            if len(row.cells) >= 2 and "作业单位作业审批人签字" == row.cells[0].text.strip():
                row.cells[1].text = "签字：未签字"
    doc.save(d_no / "有限空间作业审批表.docx")
    parsed_no = parse_job_dir(d_no, "R16-NO", kg)
    assert parsed_no["permit"]["approver"]["signed"]["v"] is False
    kg.put_job("R16-NO", "permit_check", "未签字", {}, parsed_no)
    assert Service(kg).job_check("R16-NO")["结论"] == "不得作业"

    # 审批表写“签字：待签” → 记入 _issues 且字段缺失，判定“需补证”
    d_wait = tmp_path / "待签"
    render_job(sample(), d_wait, "R16-WAIT")
    doc2 = Document(d_wait / "有限空间作业审批表.docx")
    for tbl in doc2.tables:
        for row in tbl.rows:
            if len(row.cells) >= 2 and "作业单位作业审批人签字" == row.cells[0].text.strip():
                row.cells[1].text = "签字：待签"
    doc2.save(d_wait / "有限空间作业审批表.docx")
    parsed_wait = parse_job_dir(d_wait, "R16-WAIT", kg)
    assert any("permit.approver.signed" in x["reason"] for x in parsed_wait["_issues"])
    kg.put_job("R16-WAIT", "permit_check", "待签", {}, parsed_wait)
    assert Service(kg).job_check("R16-WAIT")["结论"] == "需补证"


def test_r08_hazchem_subindustries_roundtrip_and_scope(tmp_path, kg):
    from shenru.assets.forms import aliases
    from shenru.reason.scope import INDUSTRY_ENUMS

    schema = yaml.safe_load((SEED / "job_facts.schema.yaml").read_text(encoding="utf-8"))
    gb = yaml.safe_load((SEED / "obligations.gb46768.yaml").read_text(encoding="utf-8"))
    form_enums = aliases()["enums"]["job.industry"]
    schema_enums = schema["sections"]["job"]["industry"]["values"]
    assert form_enums == schema_enums == list(INDUSTRY_ENUMS)
    for members in gb["scope_members"].values():
        assert set(members) <= set(form_enums)

    for idx, (ind, expected_decision) in enumerate([
        ("危险化学品生产", "无法判断"),
        ("危险化学品经营（带储存）", "无法判断"),
        ("危险化学品经营（不带储存）", "可作业"),
        ("危化品经营(不带储存)", "可作业"),
    ]):
        facts = sample()
        facts["job"]["industry"] = ind
        sub = tmp_path / f"ind-{idx}"
        render_job(facts, sub, f"R08-{idx}")
        parsed = parse_job_dir(sub, f"R08-{idx}", kg)
        assert parsed["_issues"] == []
        kg.put_job(f"R08-{idx}", "permit_check", ind, {}, parsed)
        assert check_job(kg, f"R08-{idx}")["decision"] == expected_decision
