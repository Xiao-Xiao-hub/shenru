"""E3 端到端评测：带缺陷的作业事实 → 生成企业表单文件（docx / xlsx）→ 只凭文件解析回事实 → 核查 → 与缺陷目录的预期比较。

和 e3_check.py 的区别：那边把事实直接交给引擎，只能说明规则库与缺陷目录一致；这里中间隔着真实的文件，
解析器看不到原始事实，读错、读漏任何一个栏目都会反映到核查结果上。
材料是按 GB 46768—2025 附录表单人工构造的演示材料（页脚有标注），缺陷类型取自真实事故原因。
--scan：审批表、气体检测记录、进入确认表只留“拍照件”（带倾斜和噪点的 JPG，走本地 OCR），其余材料仍是 docx / xlsx，
模拟企业把纸质表单拍照上传的情形。需要 `uv sync --extra ocr`；非 Windows 系统用 SHENRU_FORM_FONT 指定中文字体。
用法：python -m eval.e3_files [--n 60] [--scan] [--keep 目录]      # --keep 保留生成的文件，默认用完即弃的临时目录
"""
from __future__ import annotations

import argparse
import json
import tempfile
import time
from pathlib import Path

from shenru.assets.jobparse import parse_job_dir
from shenru.assets.render import render_job

from .e3_check import ROOT, run


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--keep")
    ap.add_argument("--scan", action="store_true")
    a = ap.parse_args()
    tmp = None if a.keep else tempfile.TemporaryDirectory(prefix="shenru-e3-")
    base = Path(a.keep) if a.keep else Path(tmp.name)
    base.mkdir(parents=True, exist_ok=True)
    stat = {"files": 0, "issues": 0, "render_s": 0.0, "parse_s": 0.0}

    def via_files(case_id: str, facts: dict, store) -> dict:
        d = base / case_id
        t0 = time.perf_counter()
        files = render_job(facts, d, case_id, scan=a.scan)
        if a.scan:      # 这三种表只留拍照件
            for f in list(files):
                if f.suffix in (".docx", ".xlsx") and any(k in f.name for k in ("审批表", "气体检测记录", "进入确认表")):
                    f.unlink()
                    files.remove(f)
        t1 = time.perf_counter()
        parsed = parse_job_dir(d, case_id, store=store)
        stat["render_s"] += t1 - t0
        stat["parse_s"] += time.perf_counter() - t1
        stat["files"] += len(files)
        stat["issues"] += len(parsed.get("_issues", []))
        return parsed

    res = run(a.n, transform=via_files)
    res["files"] = stat["files"]
    res["parse_issues"] = stat["issues"]
    res["render_seconds_per_case"] = round(stat["render_s"] / res["cases"], 3)
    res["parse_seconds_per_case"] = round(stat["parse_s"] / res["cases"], 3)
    out = ROOT / "eval/results"
    out.mkdir(parents=True, exist_ok=True)
    res["mode"] = "scan" if a.scan else "structured"
    (out / f"e3-{'scan' if a.scan else 'files'}-{time.strftime('%Y%m%d-%H%M%S')}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print({k: v for k, v in res.items() if k != "rows"})
    for row in res["rows"]:
        if row["missed"] or row["extra"] or row["decision"] != row["expected_decision"]:
            print("  不一致:", row)


if __name__ == "__main__":
    main()
