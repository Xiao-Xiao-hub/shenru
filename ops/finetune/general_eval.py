"""C-Eval 通用能力检查的取题与清单校验（不把公开题原文写入仓库）。

下载目录默认在仓库下的 run/ft-eval/general；仓库只保留本脚本生成的
``ceval-sample.json``（学科、行号、答案字母和来源摘要）。先试 ModelScope，
失败时才试 Hugging Face。该模块不会向模型发请求。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import sys
from typing import Any
import zipfile

SEED = 20261124
SUBJECTS = 52
PER_SUBJECT = 2
TOTAL = SUBJECTS * PER_SUBJECT
REPO = Path(__file__).resolve().parents[2]
DEFAULT_CACHE = REPO / "run/ft-eval/general/ceval"
DEFAULT_MANIFEST = REPO / "data" / "eval" / "general" / "ceval-sample.json"


def _direct_env() -> dict[str, str]:
    """数据集走国内直连，不能意外经慢代理。"""
    env = dict(os.environ)
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(key, None)
    return env


def download(cache: Path) -> str:
    """下载 C-Eval；返回实际来源。失败信息保留，便于人工诊断。"""
    cache.mkdir(parents=True, exist_ok=True)
    commands = [
        ("ModelScope", ["modelscope", "download", "--dataset", "opencompass/ceval-exam", "--local_dir", str(cache)]),
        ("Hugging Face", ["hf", "download", "ceval/ceval-exam", "ceval-exam.zip", "--repo-type", "dataset", "--local-dir", str(cache)]),
    ]
    errors: list[str] = []
    for name, command in commands:
        try:
            result = subprocess.run(command, env=_direct_env(), check=False, text=True, capture_output=True, timeout=3600)
        except (OSError, subprocess.TimeoutExpired) as exc:
            errors.append(f"{name}: {exc}")
            continue
        if result.returncode == 0:
            for archive in cache.rglob("ceval-exam*.zip"):
                with zipfile.ZipFile(archive) as zipped:
                    zipped.extractall(cache)
            return name
        errors.append(f"{name}: exit {result.returncode}: {(result.stderr or result.stdout)[-500:]}")
    raise RuntimeError("C-Eval 下载失败（已按 ModelScope → Hugging Face 尝试）：\n" + "\n".join(errors))


def val_files(cache: Path) -> list[Path]:
    files = sorted(path for path in cache.rglob("*_val.csv") if path.is_file())
    if len(files) != SUBJECTS:
        raise RuntimeError(f"C-Eval val 应为 {SUBJECTS} 个学科文件，实际为 {len(files)}：{cache}")
    names = [path.name.removesuffix("_val.csv") for path in files]
    if len(set(names)) != SUBJECTS:
        raise RuntimeError("C-Eval val 学科文件名重复")
    return files


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    if len(rows) < PER_SUBJECT:
        raise RuntimeError(f"{path} 不足 {PER_SUBJECT} 题")
    for row in rows:
        if str(row.get("answer", "")).strip().upper() not in {"A", "B", "C", "D"}:
            raise RuntimeError(f"{path} 含非 A-D 答案，停止生成清单")
    return rows


def source_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sample(cache: Path, *, seed: int = SEED) -> list[dict[str, Any]]:
    """按排序后的 52 学科用一个固定随机序列各取两行；不返回题干或选项。"""
    rng = random.Random(seed)
    picked: list[dict[str, Any]] = []
    for path in val_files(cache):
        rows = _rows(path)
        subject = path.name.removesuffix("_val.csv")
        for row_index in sorted(rng.sample(range(len(rows)), PER_SUBJECT)):
            picked.append({"dataset": "C-Eval", "split": "val", "subject": subject,
                           "row": row_index, "answer": rows[row_index]["answer"].strip().upper(),
                           "source_sha256": source_hash(path)})
    validate_manifest(picked)
    return picked


def validate_manifest(rows: list[dict[str, Any]]) -> None:
    if len(rows) != TOTAL:
        raise ValueError(f"抽样清单应为 {TOTAL} 题，实际 {len(rows)}")
    by_subject: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if set(("dataset", "split", "subject", "row", "answer", "source_sha256")) - set(row):
            raise ValueError("抽样清单字段不完整")
        if row["dataset"] != "C-Eval" or row["split"] != "val" or row["answer"] not in {"A", "B", "C", "D"}:
            raise ValueError("抽样清单包含非法来源、切分或答案")
        if not isinstance(row["row"], int) or row["row"] < 0 or len(str(row["source_sha256"])) != 64:
            raise ValueError("抽样清单行号或摘要非法")
        by_subject.setdefault(row["subject"], []).append(row)
    if len(by_subject) != SUBJECTS or any(len(items) != PER_SUBJECT for items in by_subject.values()):
        raise ValueError("抽样清单必须为 52 学科各 2 题")
    if any(len({item["row"] for item in items}) != PER_SUBJECT for items in by_subject.values()):
        raise ValueError("同一学科抽到了重复行")


def write_manifest(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def read_manifest(path: Path) -> list[dict[str, Any]]:
    value = json.loads(path.read_text("utf-8"))
    if not isinstance(value, list):
        raise ValueError("抽样清单必须是 JSON 数组")
    return value


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--download", action="store_true", help="先下载；未指定则只读取已有缓存")
    parser.add_argument("--verify", action="store_true", help="只校验仓库清单，不读公开题")
    options = parser.parse_args()
    if options.verify:
        validate_manifest(read_manifest(options.manifest))
        print(f"已校验 {options.manifest}：{TOTAL} 题，{SUBJECTS} 学科各 {PER_SUBJECT} 题")
        return
    if options.download:
        print("下载来源：" + download(options.cache))
    rows = sample(options.cache)
    write_manifest(options.manifest, rows)
    print(f"已写抽样清单 {options.manifest}：种子 {SEED}，{TOTAL} 题")


if __name__ == "__main__":
    main()
